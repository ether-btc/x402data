"""Command line and reserve-before-pay fetch orchestration."""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import budget
import ledger
import offers
import snapshot
import pay
from offers import DEFAULT_VENDOR, VENDORS
from pay import Payment
from sources import x_search

ROOT = Path(__file__).resolve().parent
BUDGET_PIN = "ba418fdb742ba064cc41dbd4b8c5d05d6a401930f7aa80fba6c205d4d58c8b30"


def policy():
    return budget.load(ROOT / "budget.json", BUDGET_PIN)


def read_offer(path, query=None, vendor=None):
    return offers.decode(Path(path).read_bytes(), query, vendor)


def make_plan(query, pages, cap, offer, armed, *, nonce=None):
    ceiling = policy()["cap"]
    if type(pages) is not int or not 1 <= pages <= budget.MAX_PAGES:
        raise ValueError("invalid planned page count")
    if type(cap) is not int or not pages * offer.amount <= cap <= ceiling:
        raise ValueError("plan exceeds the budget or cannot cover its pages")
    if nonce is None:
        nonce = uuid4().hex
    try:
        if not isinstance(nonce, str) or UUID(hex=nonce).hex != nonce:
            raise ValueError("invalid plan nonce")
    except (ValueError, AttributeError) as exc:
        raise ValueError("invalid plan nonce") from exc
    plan = dict(query=query, planned_pages=pages, cap=cap, armed=armed, vendor=offer.vendor,
                offer_amount=offer.amount, nonce=nonce)
    plan["plan_id"] = snapshot.digest(snapshot.canonical(plan))
    return plan


def _week(now):
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02}"


def _weekly_fetches(entries, now):
    cutoff = now - timedelta(days=7)
    count = 0
    for row in entries:
        if row["state"] != "started":
            continue
        if "started_at" in row:
            started = datetime.fromisoformat(row["started_at"])
            if cutoff <= started:
                count += 1
        elif row["week"] == _week(now):
            count += 1
    return count


def _failure(payment, price, limit):
    if payment.amount > limit:
        return "PAYMENT_REJECTED"
    if payment.amount == 0 and payment.status in (404, 410):
        return "ROUTE_DEAD"
    if payment.amount != price or payment.status in (402, 403):
        return "PAYMENT_REJECTED"
    if not 200 <= payment.status < 300:
        return "VENDOR_BUG"
    return None


def fetch(plan, offer, transport, root, *, now=None):
    if plan.get("armed") is not True:
        raise ValueError("unarmed plan")
    try:
        _, entry = offers.lookup(url=(plan.get("vendor") or {}).get("url"))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"ROUTE_DEAD: {exc}") from exc
    vendor = offer.vendor
    if (offer.amount != entry["amount"]
            or vendor.get("url") != entry["base_url"]
            or vendor.get("network") != entry["network"]
            or vendor.get("asset") != entry["asset"]
            or not isinstance(vendor.get("payTo"), str)
            or vendor["payTo"].lower() != entry["pay_to"].lower()
            or (entry["pin"] == "offer"
                and vendor.get("offer_sha256") != entry["offer_pin"])):
        raise ValueError("ROUTE_DEAD: offer differs from pin")
    expected = make_plan(plan["query"], plan["planned_pages"], plan["cap"], offer, True,
                         nonce=plan["nonce"])
    if plan != expected:
        raise ValueError("ROUTE_DEAD: plan or offer differs from pin")
    now = now or datetime.now(timezone.utc)
    now = now.astimezone(timezone.utc)
    plan_id = plan["plan_id"]
    state = Path(root)
    published = snapshot.existing(state / "snapshots", plan_id, plan)
    if published is not None:
        return published
    precheck = getattr(transport, "precheck", None)
    if precheck is not None:
        try:
            precheck()
        except Exception as exc:
            raise ValueError("BALANCE_UNREADABLE: unable to read Base USDC balance") from exc
    with ledger.locked(state / "ledger.jsonl") as stream:
        published = snapshot.existing(state / "snapshots", plan_id, plan)
        if published is not None:
            return published
        prior = ledger.rows(stream)
        if any(row["plan_id"] == plan_id for row in prior):
            raise ValueError("plan already attempted")
        week = _week(now)
        if _weekly_fetches(prior, now) >= policy()["weekly_limit"]:
            raise ValueError("weekly fetch limit reached")
        before = ledger.spent(prior)
        receipts = [ledger.append(stream, plan_id=plan_id, state="started", week=week,
                                  started_at=now.isoformat())]
        calls, bodies, posts = [], [], []
        cursor, seen, seen_ids = None, set(), set()
        spent, delivered = 0, 0
        failure = None
        for seq in range(1, plan["planned_pages"] + 1):
            url = x_search.request_url(plan["query"], cursor, plan["vendor"]["url"])
            # A pre-payment refusal (page outside the plan, or a price above the remaining
            # allowance) is still a failure of the snapshot: record it and break, so the
            # degraded manifest exists instead of escaping as a bare ValueError.
            try:
                limit = budget.page_limit(plan, seq, spent, offer.amount)
            except ValueError:
                failure, amount = "ROUTE_DEAD", 0
                break
            receipts.append(ledger.append(stream, plan_id=plan_id, seq=seq, state="intent",
                                          reserved=limit, page_cursor=cursor))
            payment = None
            try:
                payment = transport(url, limit)
            except offers.RouteDead:
                failure, amount = "ROUTE_DEAD", 0
            except Exception as exc:
                failure, amount = "ROUTE_DEAD", None
                detail = f"{type(exc).__name__}: {exc}".encode("unicode_escape").decode("ascii")
                try:
                    print(f"page {seq} transport failed: {detail}", file=sys.stderr)
                except (OSError, ValueError):
                    pass
            else:
                amount = max(0, payment.amount)
                failure = _failure(payment, offer.amount, limit)
                calls.append(dict(seq=seq, request_sha256=snapshot.digest(url.encode()),
                                  http_status=payment.status,
                                  charge_usdc_micros=amount,
                                  economic_delta_usdc_micros=payment.amount,
                                  balance_before=payment.balance_before,
                                  balance_after=payment.balance_after,
                                  body_sha256=snapshot.digest(payment.body),
                                  body_bytes=len(payment.body), page_cursor=cursor))
                bodies.append(payment.body)
                if failure is None:
                    try:
                        page_posts, next_cursor = x_search.unique_page(payment.body, seen_ids)
                        seen.add(cursor)
                        if next_cursor is not None and next_cursor in seen:
                            raise ValueError("repeated cursor")
                    except (ValueError, KeyError, TypeError):
                        failure = "VENDOR_BUG"
                    else:
                        posts.extend(page_posts)
                        delivered += 1
                        cursor = next_cursor
                        if cursor is None and seq < plan["planned_pages"]:
                            failure = "VENDOR_BUG"
            delta = payment.amount if payment is not None else None
            charge = (0 if delta is not None and delta < 0 else
                      max(limit, amount or 0) if failure else amount)
            if payment is not None:
                calls[-1]["charge_usdc_micros"] = charge
            outcome = dict(plan_id=plan_id, seq=seq, charge_usdc_micros=charge,
                           economic_delta_usdc_micros=delta)
            if failure:
                outcome.update(state="failed", failure=failure)
            else:
                outcome.update(state="settled")
            receipts.append(ledger.append(stream, **outcome))
            spent += max(limit, charge) if failure else charge
            if failure:
                break
        total = sum(row["charge_usdc_micros"] for row in receipts
                    if row["state"] in ("settled", "failed"))
        manifest = dict(schema_version=2, source="x_search", query=plan["query"], plan=plan,
                        vendor=offer.vendor, calls=calls, total_usdc_micros=total,
                        completeness=snapshot.completeness(plan["planned_pages"], calls, delivered,
                                                           cursor, failure),
                        degraded=failure is not None,
                        budget=dict(plan_id=plan_id, cap=plan["cap"], spent_before=before,
                                    spent_after=before + spent))
        return snapshot.publish(state / "snapshots", now.date().isoformat(),
                                manifest, posts, bodies, receipts)


def fixture_transport(paths, price):
    pages = iter(paths)
    balance = len(paths) * price

    def call(url, limit):
        nonlocal balance
        try:
            path = next(pages)
        except StopIteration as exc:
            raise offers.RouteDead("no fixture for request") from exc
        body = Path(path).read_bytes()
        before = balance
        balance -= price
        return Payment(body, 200, before, balance)

    return call


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    commands = parser.add_subparsers(dest="verb", required=True)
    for name in ("offers", "plan", "fetch"):
        commands.add_parser(name).add_argument("--header", type=Path, required=True)
    viewer = commands.choices["offers"]
    viewer.add_argument("--vendor", choices=sorted(VENDORS))
    viewer.add_argument("--query")
    planner = commands.choices["plan"]
    planner.add_argument("--vendor", choices=sorted(VENDORS), default=DEFAULT_VENDOR)
    planner.add_argument("--query", required=True)
    planner.add_argument("--pages", type=int, required=True)
    planner.add_argument("--cap", type=int)
    planner.add_argument("--arm", action="store_true")
    fetcher = commands.choices["fetch"]
    fetcher.add_argument("plan", type=Path)
    commands.add_parser("verify").add_argument("snapshot", type=Path)
    commands.add_parser("ls")
    commands.add_parser("budget")
    transport = fetcher.add_mutually_exclusive_group(required=True)
    transport.add_argument("--fixture-body", action="append", type=Path)
    transport.add_argument("--live", action="store_true")
    args = parser.parse_args(argv)
    if args.verb == "fetch" and args.live and args.state is None:
        parser.error("--live requires an explicit --state")
    if args.state is None:
        args.state = ROOT / ".fixture-state"
    try:
        if args.verb == "fetch":
            plan = json.loads(args.plan.read_bytes())
            if not isinstance(plan, dict):
                raise ValueError("ROUTE_DEAD: invalid plan")
            vendor_block = plan.get("vendor")
            if not isinstance(vendor_block, dict):
                raise ValueError("ROUTE_DEAD: invalid plan vendor")
            offer = read_offer(args.header, plan.get("query"), vendor_block.get("name"))
            # Refuse on the decoded offer, before any live transport exists.
            if args.live and VENDORS[offer.vendor["name"]]["retired"]:
                raise ValueError("ROUTE_DEAD: vendor retired")
            if args.live and vendor_block != offer.vendor:
                raise ValueError("ROUTE_DEAD: plan vendor differs from offer")
        elif args.verb in ("offers", "plan"):
            offer = read_offer(args.header, args.query, args.vendor)
        if args.verb == "offers":
            result = {**offer.vendor, "amount_usdc_micros": offer.amount}
        elif args.verb == "plan":
            cap = args.cap if args.cap is not None else args.pages * offer.amount
            result = make_plan(args.query, args.pages, cap, offer, args.arm)
        elif args.verb == "fetch":
            transport = pay.live_transport() if args.live else fixture_transport(
                args.fixture_body, offer.amount)
            path = fetch(plan, offer, transport, args.state)
            print(path)
            return int(json.loads((path / "manifest.json").read_bytes())["degraded"])
        elif args.verb == "verify":
            result = snapshot.verify(args.snapshot)
        elif args.verb == "ls":
            result = sorted(str(path.parent) for path in args.state.glob(
                "snapshots/x_search/*/*/manifest.json") if not path.parent.name.startswith("."))
        else:
            result = policy()
            path = args.state / "ledger.jsonl"
            entries = []
            if path.exists():
                with ledger.locked(path) as stream:
                    entries = ledger.rows(stream)
            result.update(spent_or_reserved_usdc_micros=ledger.spent(entries),
                          weekly_fetches=_weekly_fetches(entries, datetime.now(timezone.utc)))
        print(snapshot.canonical(result).decode())
        return 0
    except (ValueError, KeyError, TypeError, OSError, EOFError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
