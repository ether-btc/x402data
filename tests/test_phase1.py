import base64
import gzip
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import budget
import cli
import ledger
import offers
import snapshot
from pay import Payment, bankr_call

FIXTURES = Path(__file__).parent / "fixtures"
HEADER = FIXTURES / "offer.b64"
BODY = FIXTURES / "search-response.json"
NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def plan(query="x402 -is:retweet", pages=1, armed=True):
    offer = cli.read_offer(HEADER)
    return cli.make_plan(query, pages, pages * offer.amount, offer, armed), offer


def run(root, query, bodies):
    armed, offer = plan(query, len(bodies))
    return cli.fetch(armed, offer, cli.fixture_transport(bodies, offer.amount),
                     root, now=NOW)


def test_recorded_offer():
    offer = cli.read_offer(HEADER)
    assert offer.amount == 3000
    assert offer.vendor["network"] == "eip155:8453"
    assert offer.vendor["asset"] == offers.USDC
    assert offer.vendor["payTo"] == "0xf08e0d1dC12420E22122e630e5bD4B2A1d2B43B2"
    with pytest.raises(offers.RouteDead, match="differs from pin"):
        offers.decode(HEADER.read_bytes(), offer.vendor["url"], "0" * 64)


def test_placeholder_zero_spend(tmp_path, capsys):
    with pytest.raises(SystemExit) as failure:
        cli.main(["--state", str(tmp_path), "offers", "--header",
                  str(FIXTURES / "placeholder.b64")])
    assert failure.value.code == 1
    assert "ROUTE_DEAD" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_unarmed(tmp_path):
    draft, offer = plan(armed=False)
    with pytest.raises(ValueError, match="unarmed"):
        cli.fetch(draft, offer, pytest.fail, tmp_path, now=NOW)
    assert list(tmp_path.iterdir()) == []


def test_weekly_limit(tmp_path):
    run(tmp_path, "one", [BODY])
    run(tmp_path, "two", [BODY])
    armed, offer = plan("three")
    with pytest.raises(ValueError, match="weekly fetch limit"):
        cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW)


def test_page_limits():
    armed, offer = plan(pages=3)
    with pytest.raises(ValueError, match="outside plan"):
        budget.page_limit(armed, 4, 0, offer.amount)
    with pytest.raises(ValueError, match="above allowance"):
        budget.page_limit(armed, 3, 6001, offer.amount)
    with pytest.raises(ValueError, match="above allowance"):
        budget.page_limit(armed, 1, 0, offer.amount + 1)


def test_missing_page_seven(tmp_path):
    calls = [{"seq": seq, "page_cursor": str(seq)} for seq in range(1, 9) if seq != 7]
    manifest = dict(schema_version=2, source="x_search",
                    completeness=snapshot.completeness(8, calls, 7),
                    degraded=True, budget={"plan_id": "missing-seven"})
    path = snapshot.publish(tmp_path, "2026-12-02", manifest, [], [], [])
    with pytest.raises(ValueError, match="gap_detected=true"):
        snapshot.verify(path)


def test_cursor_dedup_and_republish(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    last = tmp_path / "last.json"
    second = dict(recorded["tweets"][0], id="new-post")
    last.write_text(json.dumps({**recorded, "tweets": recorded["tweets"] + [second],
                                "has_next_page": False, "next_cursor": ""}))
    armed, offer = plan("two pages", 2)
    path = cli.fetch(armed, offer, cli.fixture_transport([BODY, last], offer.amount),
                     tmp_path, now=NOW)
    verified = snapshot.verify(path)
    assert verified["calls"][1]["page_cursor"] == recorded["next_cursor"]
    assert verified["total_usdc_micros"] == 6000
    assert verified["completeness"]["classification"] == "exhaustive"
    assert len((path / "posts.jsonl").read_bytes().splitlines()) == 2
    assert gzip.decompress((path / "raw/call-001.json.gz").read_bytes()) == BODY.read_bytes()
    single = snapshot.verify(run(tmp_path, "one page", [BODY]))
    assert single["completeness"]["classification"] == "bounded"
    assert single["completeness"]["next_cursor"] == recorded["next_cursor"]
    journal = tmp_path / "ledger.jsonl"
    original = journal.read_bytes()
    assert cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW) == path
    assert journal.read_bytes() == original
    (path / "raw/call-001.json.gz").write_bytes(gzip.compress(b"{}"))
    with pytest.raises(ValueError, match="body hash"):
        snapshot.verify(path)


def test_crash_counts_reservation_and_disallows_repay(tmp_path):
    armed, offer = plan()
    def crashed(url, limit):
        raise SystemExit(4)

    with pytest.raises(SystemExit):
        cli.fetch(armed, offer, crashed, tmp_path, now=NOW)
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        assert ledger.spent(ledger.rows(stream)) == 3000
    with pytest.raises(ValueError, match="already attempted"):
        cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW)


@pytest.mark.parametrize(("status", "after", "failure"), [
    (404, 9000, "ROUTE_DEAD"),
    (403, 6000, "PAYMENT_REJECTED"),
    (200, 9000, "PAYMENT_REJECTED"),
    (500, 6000, "VENDOR_BUG"),
    (200, 6000, "VENDOR_BUG"),
])
def test_failure_stops_fetch(tmp_path, status, after, failure):
    armed, offer = plan(pages=3)
    calls = []

    def transport(url, limit):
        calls.append(url)
        return Payment(b"bad json", status, 9000, after)

    published = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert len(calls) == 1
    assert json.loads((published / "manifest.json").read_bytes())["degraded"]
    receipts = (published / "receipts/payments.jsonl").read_bytes().splitlines()
    assert json.loads(receipts[-1])["failure"] == failure
    with pytest.raises(ValueError):
        snapshot.verify(published)


def test_wrapper_uses_balance_delta():
    balances = iter([10000, 7000])
    def runner(argv, **kwargs):
        assert argv == ["bankr", "x402", "call", "https://example.test",
                        "-X", "GET", "--max-payment", "0.003000", "-y", "--raw"]
        return b"Paid $99"

    result = bankr_call("https://example.test", 3000, read_balance=lambda: next(balances),
                        decode_response=lambda display: (200, b'{"ok":true}', None), run=runner)
    assert result.amount == 3000
    assert result.body == b'{"ok":true}'


def test_fetch_stops_at_planned_pages(tmp_path):
    armed, offer = plan(pages=3)
    calls = []

    def transport(url, limit):
        calls.append(url)
        body = json.dumps(dict(tweets=[dict(id=str(len(calls)), text="post")],
                               has_next_page=True, next_cursor=str(len(calls)))).encode()
        return Payment(body, 200, 3000, 0)

    path = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert len(calls) == 3
    info = snapshot.verify(path)["completeness"]
    assert info["delivered_pages"] == 3
    assert info["classification"] == "bounded"
    assert info["next_cursor"] == "3"


def test_verify_rejects_non_contiguous_cursors(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    last = tmp_path / "last.json"
    last.write_text(json.dumps({**recorded,
                                "tweets": [dict(recorded["tweets"][0], id="new-post")],
                                "has_next_page": False, "next_cursor": ""}))
    published = run(tmp_path, "cursor chain", [BODY, last])
    manifest = snapshot.verify(published)
    del manifest["snapshot_id"]
    manifest["calls"][1]["page_cursor"] = "skipped"
    manifest["completeness"]["last_cursor"] = "skipped"
    forged = snapshot.publish(tmp_path / "forged", "2026-12-02", manifest, [],
                              [BODY.read_bytes(), last.read_bytes()], [])
    with pytest.raises(ValueError, match="non-contiguous"):
        snapshot.verify(forged)


def test_verify_rejects_recomputed_forgery(tmp_path):
    published = run(tmp_path, "original query", [BODY])
    original = snapshot.verify(published)
    del original["snapshot_id"]
    body = BODY.read_bytes()
    posts, _ = cli.x_search.page(body)
    query = "EVIL QUERY"
    for index, (vendor_changes, amount, error) in enumerate([
        ({"payTo": "0x" + "0" * 40}, 12345, "payTo mismatch"),
        ({"offer_sha256": "0" * 64}, 3000, "vendor offer pin mismatch"),
        ({"payTo": "0x" + "1" * 40}, 3000, "payTo mismatch"),
        ({"network": "eip155:1"}, 3000, "network/asset mismatch"),
        ({"asset": "0x" + "1" * 40}, 3000, "network/asset mismatch"),
        ({}, 12345, "call amount != offered price"),
        ({}, 3000, "budget totals mismatch"),
    ]):
        call = dict(original["calls"][0], charge_usdc_micros=amount,
                    economic_delta_usdc_micros=amount,
                    balance_before=amount, balance_after=0,
                    request_sha256=snapshot.digest(cli.x_search.request_url(query, None).encode()))
        summary = dict(original["budget"], cap=amount, spent_after=amount)
        total = 12345 if error == "budget totals mismatch" else amount
        forged = dict(original, query=query, vendor={**original["vendor"], **vendor_changes},
                      calls=[call], budget=summary, total_usdc_micros=total)
        receipts = [dict(state="started", plan_id=summary["plan_id"], week="fake"),
                    dict(state="settled", plan_id=summary["plan_id"], seq=1, amount=amount)]
        path = snapshot.publish(tmp_path / str(index), "2026-12-02", forged, posts,
                                [body], receipts)
        with pytest.raises(ValueError, match=error):
            snapshot.verify(path)


def test_verify_rejects_receipt_digest_mismatch(tmp_path):
    published = run(tmp_path, "receipt digest", [BODY])
    snapshot.verify(published)
    path = published / "receipts/payments.jsonl"
    rows = path.read_bytes().splitlines(keepends=True)
    started = json.loads(rows[0])
    old_week = snapshot.canonical(started["week"])
    rows[0] = rows[0].replace(b'"week":' + old_week, b'"week":"2099-W99"')
    path.write_bytes(b"".join(rows))
    with pytest.raises(ValueError, match="receipts do not reconcile"):
        snapshot.verify(published)


def test_verify_rejects_unreconciled_receipts(tmp_path):
    published = run(tmp_path, "receipts", [BODY])
    path = published / "receipts/payments.jsonl"
    started, intent, settled = map(json.loads, path.read_bytes().splitlines())
    for receipts in [
        [started, intent],
        [started, intent, dict(settled, charge_usdc_micros=12345)],
        [started, intent, settled, dict(intent, seq=2)],
        [started, intent, settled, settled],
    ]:
        path.write_bytes(snapshot.jsonl(receipts))
        with pytest.raises(ValueError, match="receipts do not reconcile with calls"):
            snapshot.verify(published)


def test_transport_exception_is_route_dead_and_keeps_reservation(tmp_path):
    armed, offer = plan()

    def transport(url, limit):
        raise ConnectionError("connection refused")

    published = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        assert ledger.spent(ledger.rows(stream)) == 3000
    receipts = (published / "receipts/payments.jsonl").read_bytes().splitlines()
    failure = json.loads(receipts[-1])
    assert failure["charge_usdc_micros"] == 3000
    assert failure["economic_delta_usdc_micros"] is None
    assert failure["failure"] == "ROUTE_DEAD"


def test_offer_rejects_zero_recipient():
    challenge = json.loads(base64.b64decode(HEADER.read_bytes()))
    challenge["accepts"][0]["payTo"] = "0x" + "0" * 40
    raw = json.dumps(challenge).encode()
    with pytest.raises(offers.RouteDead, match="ROUTE_DEAD"):
        offers.decode(base64.b64encode(raw), challenge["resource"]["url"], snapshot.digest(raw))


def test_prepayment_refusal_publishes_a_degraded_snapshot(tmp_path, monkeypatch):
    """A refusal BEFORE any payment is still a failure of the snapshot: a degraded
    manifest must exist, not a bare ValueError escaping fetch. The seam is exercised by
    forcing budget.page_limit to refuse, because the pinned offer+cap arithmetic cannot."""

    def refuse(*_args, **_kwargs):
        raise ValueError("ROUTE_DEAD: page price above allowance or invalid")

    monkeypatch.setattr(budget, "page_limit", refuse)
    armed, offer = plan("prepayment refusal", pages=1)
    published = cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW)
    manifest = json.loads((published / "manifest.json").read_bytes())
    assert manifest["degraded"] is True
    assert manifest["calls"] == []
    assert manifest["total_usdc_micros"] == 0
    with pytest.raises(ValueError):
        snapshot.verify(published)


def test_recurring_plan_identity_retry_and_weekly_limit(tmp_path):
    first, offer = plan("recurring")
    second, _ = plan("recurring")
    third, _ = plan("recurring")
    assert len({first["plan_id"], second["plan_id"], third["plan_id"]}) == 3
    path = cli.fetch(first, offer, cli.fixture_transport([BODY], offer.amount), tmp_path, now=NOW)
    journal = (tmp_path / "ledger.jsonl").read_bytes()
    assert cli.fetch(first, offer, pytest.fail, tmp_path, now=NOW) == path
    assert (tmp_path / "ledger.jsonl").read_bytes() == journal
    other = cli.fetch(second, offer, cli.fixture_transport([BODY], offer.amount), tmp_path, now=NOW)
    assert other != path
    journal = (tmp_path / "ledger.jsonl").read_bytes()
    with pytest.raises(ValueError, match="weekly fetch limit"):
        cli.fetch(third, offer, pytest.fail, tmp_path, now=NOW)
    assert (tmp_path / "ledger.jsonl").read_bytes() == journal


@pytest.mark.parametrize(("after", "delta", "call_charge", "ledger_charge"), [
    (5000, 4000, 4000, 4000),
    (15000, -6000, 0, 3000),
    (9000, 0, 3000, 3000),
])
def test_payment_failure_retains_delta_and_reservation(tmp_path, after, delta, call_charge, ledger_charge):
    armed, offer = plan(pages=2)
    calls = []

    def transport(url, limit):
        calls.append(limit)
        return Payment(BODY.read_bytes(), 200, 9000, after)

    path = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert calls == [3000]
    manifest = json.loads((path / "manifest.json").read_bytes())
    started, intent, failure = map(json.loads, (path / "receipts/payments.jsonl").read_bytes().splitlines())
    assert manifest["degraded"]
    assert manifest["completeness"]["classification"] == "incomplete"
    assert manifest["calls"][0]["charge_usdc_micros"] == call_charge
    assert manifest["calls"][0]["economic_delta_usdc_micros"] == delta
    assert "amount_usdc_micros" not in manifest["calls"][0]
    assert failure["failure"] == "PAYMENT_REJECTED"
    assert intent["reserved"] == 3000
    assert failure["charge_usdc_micros"] == call_charge
    assert failure["economic_delta_usdc_micros"] == delta
    assert ledger.spent([started, intent, failure]) == ledger_charge
    assert manifest["total_usdc_micros"] == call_charge
    assert manifest["budget"]["spent_after"] == ledger_charge
    with pytest.raises(ValueError):
        snapshot.verify(path)


def test_refund_does_not_erase_prior_loss(tmp_path):
    first, offer = plan("overcharge")
    cli.fetch(first, offer, lambda *_: Payment(BODY.read_bytes(), 200, 9000, 5000),
              tmp_path, now=NOW)
    second, _ = plan("refund")
    path = cli.fetch(second, offer, lambda *_: Payment(BODY.read_bytes(), 200, 3000, 9000),
                     tmp_path, now=NOW)
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["budget"]["spent_before"] == 4000
    assert manifest["budget"]["spent_after"] == 7000
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        assert ledger.spent(ledger.rows(stream)) == 7000


@pytest.mark.parametrize("change", [
    {"has_next_page": True, "next_cursor": ""},
    {"has_next_page": True, "next_cursor": "  "},
    {"has_next_page": False, "next_cursor": "unexpected"},
    {"has_next_page": "true"},
    {"next_cursor": None},
    {"tweets": [], "has_next_page": True, "next_cursor": "next"},
])
def test_invalid_pagination_degrades_and_verify_rejects(tmp_path, change):
    body = {**json.loads(BODY.read_bytes()), **change}
    fixture = tmp_path / "invalid.json"
    fixture.write_text(json.dumps(body))
    path = run(tmp_path, "invalid pagination", [fixture])
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["degraded"]
    assert manifest["completeness"]["classification"] == "incomplete"
    assert json.loads((path / "receipts/payments.jsonl").read_bytes().splitlines()[-1])["failure"] == "VENDOR_BUG"
    with pytest.raises(ValueError):
        snapshot.verify(path)


def test_missing_pagination_field_and_early_end(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    del recorded["has_next_page"]
    missing = tmp_path / "missing.json"
    missing.write_text(json.dumps(recorded))
    path = run(tmp_path, "missing field", [missing])
    assert json.loads((path / "manifest.json").read_bytes())["degraded"]
    terminal = tmp_path / "terminal.json"
    recorded.update(has_next_page=False, next_cursor="")
    terminal.write_text(json.dumps(recorded))
    path = run(tmp_path, "early end", [terminal, terminal])
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["completeness"]["delivered_pages"] == 1
    assert manifest["completeness"]["classification"] == "incomplete"
    with pytest.raises(ValueError):
        snapshot.verify(path)


def test_verify_accepts_complete_zero_post_snapshot(tmp_path):
    fixture = tmp_path / "empty.json"
    fixture.write_text(json.dumps(dict(tweets=[], has_next_page=False, next_cursor="")))
    path = run(tmp_path, "zero posts", [fixture])
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert not manifest["degraded"]
    assert manifest["completeness"]["classification"] == "exhaustive"
    assert (path / "posts.jsonl").read_bytes() == b""
    assert snapshot.verify(path) == manifest


def test_all_duplicate_page_fails_fetch_and_forged_verification(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(json.dumps({**recorded, "next_cursor": "fresh-cursor"}))
    path = run(tmp_path, "duplicates", [BODY, duplicate])
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["degraded"]
    assert manifest["completeness"]["delivered_pages"] == 1
    assert json.loads((path / "receipts/payments.jsonl").read_bytes().splitlines()[-1])["failure"] == "VENDOR_BUG"
    with pytest.raises(ValueError):
        snapshot.verify(path)
    # Recompute the manifest and post hashes as if both pages had been accepted.
    del manifest["snapshot_id"]
    manifest["degraded"] = False
    manifest["completeness"] = snapshot.completeness(2, manifest["calls"], 2, "fresh-cursor")
    posts, _ = cli.x_search.page(BODY.read_bytes())
    forged = snapshot.publish(tmp_path / "forged", "2026-12-02", manifest, posts,
                              [BODY.read_bytes(), duplicate.read_bytes()], [])
    with pytest.raises(ValueError, match="no new posts"):
        snapshot.verify(forged)


def test_verify_rejects_forged_exhaustive_classification(tmp_path):
    path = run(tmp_path, "bounded", [BODY])
    manifest = snapshot.verify(path)
    del manifest["snapshot_id"]
    manifest["completeness"]["classification"] = "exhaustive"
    manifest["completeness"]["next_cursor"] = None
    posts, _ = cli.x_search.page(BODY.read_bytes())
    forged = snapshot.publish(tmp_path / "forged", "2026-12-02", manifest, posts,
                              [BODY.read_bytes()], [])
    with pytest.raises(ValueError, match="inconsistent completeness"):
        snapshot.verify(forged)


def test_observed_charge_over_reservation_even_at_offer_price(tmp_path, monkeypatch):
    armed, offer = plan()
    monkeypatch.setattr(budget, "page_limit", lambda *args: offer.amount - 1)
    path = cli.fetch(armed, offer, lambda *_: Payment(BODY.read_bytes(), 200, 3000, 0),
                     tmp_path, now=NOW)
    manifest = json.loads((path / "manifest.json").read_bytes())
    _, intent, outcome = map(json.loads, (path / "receipts/payments.jsonl").read_bytes().splitlines())
    assert intent["reserved"] == 2999
    assert outcome["failure"] == "PAYMENT_REJECTED"
    assert outcome["economic_delta_usdc_micros"] == 3000
    assert manifest["total_usdc_micros"] == 3000


def test_unpinned_offer_refused_before_state(tmp_path):
    offer = cli.read_offer(HEADER)
    changed = offers.Offer(offer.vendor, offer.amount + 1)
    armed = cli.make_plan("query", 1, changed.amount, changed, True)
    with pytest.raises(ValueError, match="offer differs from pin"):
        cli.fetch(armed, changed, pytest.fail, tmp_path, now=NOW)
    assert list(tmp_path.iterdir()) == []


def test_repeated_cursor_rejected_and_empty_terminal_accepted(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    repeated = tmp_path / "repeated.json"
    repeated.write_text(json.dumps({**recorded,
                                    "tweets": [dict(recorded["tweets"][0], id="new")]}))
    path = run(tmp_path, "repeated", [BODY, repeated])
    assert json.loads((path / "manifest.json").read_bytes())["degraded"]
    terminal = tmp_path / "empty.json"
    terminal.write_text(json.dumps(dict(tweets=[], has_next_page=False, next_cursor="")))
    path = run(tmp_path, "empty terminal", [BODY, terminal])
    assert snapshot.verify(path)["completeness"]["classification"] == "exhaustive"


def test_schema_version_two_only(tmp_path):
    path = run(tmp_path, "schema", [BODY])
    manifest = snapshot.verify(path)
    assert manifest["schema_version"] == 2
    manifest["schema_version"] = 1
    del manifest["snapshot_id"]
    posts, _ = cli.x_search.page(BODY.read_bytes())
    forged = snapshot.publish(tmp_path / "old", "2026-12-02", manifest, posts,
                              [BODY.read_bytes()], [])
    with pytest.raises(ValueError, match="unsupported snapshot schema"):
        snapshot.verify(forged)


def test_rolling_weekly_limit_and_legacy_rows(tmp_path):
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        for days in (6, 8):
            ledger.append(stream, plan_id=str(days), state="started",
                          started_at=(NOW - timedelta(days=days)).isoformat(), week="old")
    armed, offer = plan("rolling")
    cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount), tmp_path, now=NOW)
    another, _ = plan("limit")
    with pytest.raises(ValueError, match="weekly fetch limit"):
        cli.fetch(another, offer, pytest.fail, tmp_path, now=NOW)
    entries = [
        dict(state="started", started_at=(NOW - timedelta(days=7)).isoformat()),
        dict(state="started", started_at=(NOW - timedelta(days=7, microseconds=1)).isoformat()),
        dict(state="started", started_at=(NOW + timedelta(microseconds=1)).isoformat()),
        dict(state="started", week=cli._week(NOW)),
        dict(state="started", week=cli._week(NOW - timedelta(days=7))),
    ]
    assert cli._weekly_fetches(entries, NOW) == 3


def test_future_starts_consume_weekly_slots(tmp_path):
    run(tmp_path, "one", [BODY])
    run(tmp_path, "two", [BODY])
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        entries = ledger.rows(stream)
    assert cli._weekly_fetches(entries, NOW - timedelta(hours=1)) == 2
    armed, offer = plan("three")
    with pytest.raises(ValueError, match="weekly fetch limit"):
        cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW - timedelta(hours=1))
    assert cli._weekly_fetches(entries, NOW + timedelta(days=7, seconds=1)) == 0


def test_replay_rejects_substitute_manifest_and_corrupt_snapshot(tmp_path):
    wanted, offer = plan("wanted")
    source = run(tmp_path / "source", "different", [BODY])
    manifest = snapshot.verify(source)
    del manifest["snapshot_id"]
    manifest["budget"]["plan_id"] = wanted["plan_id"]
    manifest["plan"] = wanted
    receipts = [json.loads(line) for line in (source / "receipts/payments.jsonl").read_bytes().splitlines()]
    for row in receipts:
        row["plan_id"] = wanted["plan_id"]
    posts, _ = cli.x_search.page(BODY.read_bytes())
    root = tmp_path / "state"
    planted = snapshot.publish(root / "snapshots", "2026-12-02", manifest, posts,
                               [BODY.read_bytes()], receipts)
    with pytest.raises(ValueError, match="plan query does not match"):
        snapshot.verify(planted)
    planted_name = planted.parent / wanted["plan_id"]
    shutil.copytree(planted, planted_name)
    assert snapshot.existing(root / "snapshots", wanted["plan_id"]) is None
    actual = cli.fetch(wanted, offer, cli.fixture_transport([BODY], offer.amount), root, now=NOW)
    assert actual != planted
    assert snapshot.verify(actual)["query"] == "wanted"
    (actual / "receipts/payments.jsonl").write_bytes(b"{}\n")
    assert snapshot.existing(root / "snapshots", wanted["plan_id"], wanted) is None
    with pytest.raises(ValueError, match="already attempted"):
        cli.fetch(wanted, offer, pytest.fail, root, now=NOW)


def test_receipt_digest_and_transitions(tmp_path):
    original = run(tmp_path, "transitions", [BODY])
    manifest = snapshot.verify(original)
    receipts = [json.loads(line) for line in (original / "receipts/payments.jsonl").read_bytes().splitlines()]
    started, intent, settled = receipts
    receipt_path = original / "receipts/payments.jsonl"
    receipt_path.write_bytes(snapshot.jsonl([started, intent, dict(settled, charge_usdc_micros=1)]))
    with pytest.raises(ValueError, match="receipts do not reconcile"):
        snapshot.verify(original)
    del manifest["snapshot_id"]
    posts, _ = cli.x_search.page(BODY.read_bytes())
    variants = [
        [dict(started, seq=1), intent, settled],
        [started, settled, intent],
        [started, dict(intent, reserved=0), settled],
        [started, dict(intent, seq=2), settled],
        [started, dict(intent, plan_id="other"), settled],
        [started, intent, dict(settled, state="unknown")],
        [started, intent, dict(settled, economic_delta_usdc_micros=-1)],
        [started, intent, dict(settled, charge_usdc_micros=0)],
        [started, intent, settled, started],
        [started, intent, dict(settled, state="failed", charge_usdc_micros=0)],
        [started, intent, dict(settled, state="failed", economic_delta_usdc_micros=-1)],
    ]
    for index, rows in enumerate(variants):
        path = snapshot.publish(tmp_path / str(index), "2026-12-02", manifest, posts,
                                [BODY.read_bytes()], rows)
        with pytest.raises(ValueError, match="receipts do not reconcile"):
            snapshot.verify(path)
    path = snapshot.publish(tmp_path / "failed", "2026-12-02", manifest, posts,
                            [BODY.read_bytes()], [started, intent, dict(settled, state="failed")])
    with pytest.raises(ValueError, match="failed receipt"):
        snapshot.verify(path)


def test_failed_receipt_reconciliation(tmp_path):
    armed, offer = plan("failed receipt")
    path = cli.fetch(armed, offer, lambda *_: Payment(BODY.read_bytes(), 200, 3000, 9000),
                     tmp_path, now=NOW)
    manifest = json.loads((path / "manifest.json").read_bytes())
    rows = [json.loads(line) for line in (path / "receipts/payments.jsonl").read_bytes().splitlines()]
    assert snapshot._verify_receipts(path, manifest["calls"], armed["plan_id"],
                                     manifest["receipts_sha256"])
    del manifest["snapshot_id"]
    for index, field in enumerate(("charge_usdc_micros", "economic_delta_usdc_micros")):
        bad = [*rows[:-1], dict(rows[-1], **{field: 1})]
        forged = snapshot.publish(tmp_path / str(index), "2026-12-02", manifest, [],
                                  [BODY.read_bytes()], bad)
        with pytest.raises(ValueError, match="receipts do not reconcile"):
            snapshot.verify(forged)


def test_publish_does_not_overwrite_unverified_target(tmp_path):
    path = run(tmp_path, "collision", [BODY])
    manifest = snapshot.verify(path)
    receipts = [json.loads(line) for line in (path / "receipts/payments.jsonl").read_bytes().splitlines()]
    posts, _ = cli.x_search.page(BODY.read_bytes())
    del manifest["snapshot_id"]
    (path / "raw/call-001.json.gz").write_bytes(b"corrupt")
    with pytest.raises(FileExistsError, match="already exists"):
        snapshot.publish(tmp_path / "snapshots", "2026-12-02", manifest, posts,
                         [BODY.read_bytes()], receipts)
    assert (path / "raw/call-001.json.gz").read_bytes() == b"corrupt"


@pytest.mark.parametrize(("field", "value", "message"), [
    ("cap", 999999, "budget cap does not match"),
    ("plan_id", "fabricated", "budget plan ID does not match"),
])
def test_verify_rejects_budget_plan_mismatch(tmp_path, field, value, message):
    path = run(tmp_path, "budget mismatch", [BODY])
    manifest = snapshot.verify(path)
    manifest.pop("snapshot_id")
    manifest["budget"][field] = value
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest))
    with pytest.raises(ValueError, match=message):
        snapshot.verify(forged)


@pytest.mark.parametrize("manifest", [{}, [], None])
def test_verify_rejects_missing_snapshot_id_or_non_object(tmp_path, manifest):
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="manifest.*snapshot ID"):
        snapshot.verify(tmp_path)


def test_verify_rejects_inconsistent_plan_id(tmp_path):
    path = run(tmp_path, "plan mismatch", [BODY])
    manifest = snapshot.verify(path)
    manifest.pop("snapshot_id")
    manifest["plan"]["cap"] += 1
    manifest["budget"]["cap"] += 1
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest))
    with pytest.raises(ValueError, match="plan ID mismatch"):
        snapshot.verify(forged)


@pytest.mark.parametrize(("field", "value", "message"), [
    ("query", "altered query", "plan query does not match"),
    ("planned_pages", 2, "plan planned_pages does not match"),
])
def test_verify_rejects_plan_manifest_mismatch(tmp_path, field, value, message):
    path = run(tmp_path, "plan manifest mismatch", [BODY])
    manifest = snapshot.verify(path)
    manifest.pop("snapshot_id")
    plan = manifest["plan"]
    plan[field] = value
    plan.pop("plan_id")
    plan["plan_id"] = snapshot.digest(snapshot.canonical(plan))
    manifest["budget"]["plan_id"] = plan["plan_id"]
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest))
    with pytest.raises(ValueError, match=message):
        snapshot.verify(forged)


def test_verify_accepts_internally_consistent_fabricated_snapshot(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps({**recorded, "has_next_page": True,
                                 "next_cursor": "synthetic-cursor"}))
    second.write_text(json.dumps({**recorded,
                                  "tweets": [dict(recorded["tweets"][0], id="synthetic-post")],
                                  "has_next_page": False, "next_cursor": ""}))
    path = run(tmp_path, "fabricated query", [first, second])
    manifest = snapshot.verify(path)
    assert manifest["calls"][1]["page_cursor"] == "synthetic-cursor"
    assert manifest["completeness"]["classification"] == "exhaustive"


def test_spent_reconciles_legacy_and_current_rows():
    entries = [
        dict(state="intent", plan_id="legacy", seq=1, reserved=5000),
        dict(state="settled", plan_id="legacy", seq=1, amount=3000),
        dict(state="intent", plan_id="current", seq=1, reserved=4000),
        dict(state="settled", plan_id="current", seq=1, charge_usdc_micros=2500),
    ]
    assert ledger.spent(entries) == 5500


@pytest.mark.parametrize("value", [True, 1.5, -500, None])
@pytest.mark.parametrize("field", ["reserved", "settled", "failed", "legacy"])
def test_spent_rejects_invalid_amounts(value, field):
    intent = dict(state="intent", plan_id="p", seq=1, reserved=5000)
    entries = [intent]
    if field == "reserved":
        intent["reserved"] = value
    else:
        outcome = dict(state="settled" if field == "legacy" else field, plan_id="p", seq=1)
        outcome["amount" if field == "legacy" else "charge_usdc_micros"] = value
        entries.append(outcome)
    with pytest.raises(ValueError, match="^invalid ledger amount$"):
        ledger.spent(entries)


def audit_result(path, capsys, expected_id=None):
    status = cli.main(["audit", str(path), "--expected-id",
                       path.name if expected_id is None else expected_id])
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["eligibility"] is False
    return status, report, captured.out


def test_audit_recorded_fixture_is_deterministic_and_offline(tmp_path, capsys, monkeypatch):
    import socket
    import subprocess

    path = run(tmp_path, "recorded", [BODY])

    def forbidden(*args, **kwargs):
        pytest.fail("audit attempted an operation outside the snapshot")

    original_open = Path.open

    def snapshot_read(file, mode="r", *args, **kwargs):
        assert file.is_relative_to(path)
        assert mode == "rb"
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(cli, "policy", forbidden)
    monkeypatch.setattr(Path, "open", snapshot_read)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    status, report, raw = audit_result(path, capsys)
    assert audit_result(path, capsys) == (status, report, raw)
    assert status == 2
    assert report == dict(snapshot_id=path.name, query="recorded",
                          classification="bounded", posts_count=1,
                          posts_sha256=snapshot.verify(path)["posts_sha256"],
                          first_post_at="2026-12-02T16:00:38+00:00",
                          last_post_at="2026-12-02T16:00:38+00:00",
                          eligibility=False, integrity="verified",
                          reason="availability_unproven", profitability_claim=False,
                          score_provenance="not_assessed", vendor_authorship="not_proven",
                          complete_coverage="not_proven")


def test_audit_fabricated_matching_id_is_ineligible(tmp_path, capsys):
    recorded = json.loads(BODY.read_bytes())
    original = recorded["tweets"][0]
    fixture = tmp_path / "fabricated.json"
    fixture.write_text(json.dumps(dict(
        tweets=[dict(original, id="a", createdAt="Thu Dec 03 01:00:00 +0200 2026"),
                dict(original, id="z", createdAt="Mon Nov 30 23:00:00 -0200 2026")],
        has_next_page=False, next_cursor="")))
    path = run(tmp_path, "fabricated query", [fixture])
    assert snapshot.verify(path)["snapshot_id"] == path.name
    status, report, _ = audit_result(path, capsys)
    assert status == 2
    assert report["integrity"] == "verified"
    assert report["reason"] == "availability_unproven"
    assert report["classification"] == "exhaustive"
    assert report["posts_count"] == 2
    assert report["first_post_at"] == "2026-12-01T01:00:00+00:00"
    assert report["last_post_at"] == "2026-12-02T23:00:00+00:00"


def test_audit_empty(tmp_path, capsys):
    fixture = tmp_path / "empty.json"
    fixture.write_text(json.dumps(dict(tweets=[], has_next_page=False, next_cursor="")))
    path = run(tmp_path, "empty query", [fixture])
    status, report, _ = audit_result(path, capsys)
    assert status == 2
    assert report["reason"] == "empty"
    assert report["classification"] == "exhaustive"
    assert report["posts_count"] == 0
    assert report["first_post_at"] is report["last_post_at"] is None


@pytest.mark.parametrize("value", [None, 42, "not a date", "Wed Dec 02 16:00:38 2026",
                                   "Wed Dec 02 16:00:38 +0060 2026"])
def test_audit_invalid_or_missing_timestamp(tmp_path, capsys, value):
    body = json.loads(BODY.read_bytes())
    if value is None:
        del body["tweets"][0]["createdAt"]
    else:
        body["tweets"][0]["createdAt"] = value
    fixture = tmp_path / "invalid-time.json"
    fixture.write_text(json.dumps(body))
    path = run(tmp_path, "timestamp check", [fixture])
    status, report, _ = audit_result(path, capsys)
    assert status == 1
    assert report["integrity"] == "verified"
    assert report["reason"] == "invalid_post_timestamp"
    assert report["posts_count"] == 1
    assert report["first_post_at"] is report["last_post_at"] is None


@pytest.mark.parametrize("artifact,data", [
    ("raw/call-001.json.gz", b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff\x07"),
    ("posts.jsonl", b"{}\n"),
    ("receipts/payments.jsonl", b"{}\n"),
])
def test_audit_tamper(tmp_path, capsys, artifact, data):
    path = run(tmp_path, "tamper check", [BODY])
    (path / artifact).write_bytes(data)
    status, report, raw = audit_result(path, capsys)
    assert status == 1
    assert report["reason"] == "snapshot_verification_failed"
    assert audit_result(path, capsys) == (status, report, raw)


def test_audit_invalid_schema_and_expected_id(tmp_path, capsys):
    path = run(tmp_path, "schema check", [BODY])
    for expected_id, reason in [("bad-id", "invalid_expected_id"),
                                ("0" * 64, "snapshot_id_mismatch")]:
        status, report, _ = audit_result(path, capsys, expected_id)
        assert (status, report["reason"]) == (1, reason)

    manifest = snapshot.verify(path)
    del manifest["snapshot_id"]
    manifest["schema_version"] = 1
    posts, _ = cli.x_search.page(BODY.read_bytes())
    old_path = snapshot.publish(tmp_path / "old", "2026-12-02", manifest, posts,
                                [BODY.read_bytes()], [])
    status, report, _ = audit_result(old_path, capsys)
    assert (status, report["reason"]) == (1, "snapshot_verification_failed")


@pytest.mark.parametrize("extra", [[], ["--expected-id", "0" * 64,
                                        "--decision-at", "2026-12-04T00:00:00Z"]])
def test_audit_invalid_arguments(capsys, extra):
    with pytest.raises(SystemExit) as exc:
        cli.main(["audit", "snapshot", *extra])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["reason"] == "invalid_arguments"


@pytest.mark.parametrize("violation", ["ancestor", "artifact", "fifo", "date", "leaf"])
def test_audit_rejects_unsuitable_static_paths(tmp_path, capsys, violation):
    import os

    root = tmp_path / "export"
    path = run(root, "path check", [BODY])
    expected_id = path.name
    if violation == "ancestor":
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        path = alias / path.relative_to(root)
    elif violation in ("artifact", "fifo"):
        artifact = path / "posts.jsonl"
        moved = artifact.rename(tmp_path / "moved")
        if violation == "artifact":
            artifact.symlink_to(moved)
        else:
            os.mkfifo(artifact)
    elif violation == "date":
        parent = path.parent.rename(path.parent.with_name("2026-02-30"))
        path = parent / expected_id
    else:
        path = path.rename(path.with_name("f" * 64))

    status, report, _ = audit_result(path, capsys, expected_id)
    reason = "snapshot_id_mismatch" if violation == "leaf" else "invalid_snapshot_path"
    assert (status, report["reason"]) == (1, reason)
