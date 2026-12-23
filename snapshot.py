"""Publish immutable snapshots and verify them before consumption."""
import gzip
import hashlib
import json
import os
import re
import shutil
import tempfile
import zlib
from pathlib import Path

from ledger import sync_directory
from offers import lookup
from sources.x_search import unique_page, request_url


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def jsonl(items):
    return b"".join(canonical(item) + b"\n" for item in items)


def posts_bytes(posts):
    by_id = {}
    for post in posts:
        by_id.setdefault(post["id"], post)
    return jsonl(by_id[key] for key in sorted(by_id))


def completeness(planned, calls, delivered, next_cursor=None, failure=None):
    complete = delivered == planned and failure is None
    classification = ("incomplete" if not complete else
                      "bounded" if next_cursor is not None else "exhaustive")
    return dict(planned_pages=planned, delivered_pages=delivered,
                first_cursor=calls[0]["page_cursor"] if calls else None,
                last_cursor=calls[-1]["page_cursor"] if calls else None,
                next_cursor=next_cursor, classification=classification,
                gap_detected=not complete)


def existing(root, plan_id, plan=None):
    for path in sorted(Path(root).glob("x_search/*/*/manifest.json")):
        if path.parent.name.startswith("."):
            continue
        try:
            manifest = verify(path.parent)
            saved_plan = manifest["plan"]
            unsigned_plan = {key: value for key, value in saved_plan.items() if key != "plan_id"}
            if (saved_plan["plan_id"] == plan_id
                    and digest(canonical(unsigned_plan)) == plan_id
                    and manifest["budget"]["plan_id"] == plan_id
                    and manifest["query"] == saved_plan["query"]
                    and manifest["completeness"]["planned_pages"] == saved_plan["planned_pages"]
                    and (plan is None or saved_plan == plan)):
                return path.parent
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError,
                EOFError, OverflowError, zlib.error):
            continue
    return None


def _write(path, raw):
    with path.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def publish(root, date, manifest, posts, bodies, receipts):
    previous = existing(root, manifest["budget"]["plan_id"], manifest.get("plan"))
    if previous is not None:
        candidate = verify(previous)
        if (candidate["query"] == manifest.get("query")
                and candidate["completeness"]["planned_pages"]
                == manifest["completeness"]["planned_pages"]):
            return previous
    post_data = posts_bytes(posts)
    receipt_data = jsonl(receipts)
    document = {**manifest, "posts_sha256": digest(post_data),
                "receipts_sha256": digest(receipt_data)}
    document["snapshot_id"] = digest(canonical(document))
    parent = Path(root) / "x_search" / date
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / document["snapshot_id"]
    if target.exists():
        raise FileExistsError(f"snapshot directory already exists: {target}")
    staging = Path(tempfile.mkdtemp(prefix=".tmp-", dir=parent))
    try:
        (staging / "raw").mkdir()
        (staging / "receipts").mkdir()
        for seq, body in enumerate(bodies, 1):
            _write(staging / "raw" / f"call-{seq:03}.json.gz", gzip.compress(body, mtime=0))
        _write(staging / "receipts/payments.jsonl", receipt_data)
        _write(staging / "posts.jsonl", post_data)
        _write(staging / "manifest.json", canonical(document) + b"\n")
        for directory in (staging / "raw", staging / "receipts", staging):
            sync_directory(directory)
        os.rename(staging, target)
        for directory in (parent, parent.parent, parent.parent.parent):
            sync_directory(directory)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return target


def _verify_receipts(path, calls, plan_id, expected_hash):
    error = "receipts do not reconcile with calls"
    try:
        raw = (path / "receipts/payments.jsonl").read_bytes()
        if digest(raw) != expected_hash:
            raise ValueError(error)
        rows = [json.loads(line) for line in raw.splitlines()]
        if (len(rows) != 1 + 2 * len(calls) or not isinstance(rows[0], dict)
                or rows[0].get("state") != "started" or "seq" in rows[0]
                or rows[0].get("plan_id") != plan_id):
            raise ValueError(error)
        failed = False
        for seq, call in enumerate(calls, 1):
            intent, outcome = rows[2 * seq - 1:2 * seq + 1]
            if (not isinstance(intent, dict) or not isinstance(outcome, dict)
                    or intent.get("state") != "intent"
                    or outcome.get("state") not in ("settled", "failed")
                    or type(intent.get("seq")) is not int or intent["seq"] != seq
                    or type(outcome.get("seq")) is not int or outcome["seq"] != seq
                    or intent.get("plan_id") != plan_id or outcome.get("plan_id") != plan_id
                    or type(intent.get("reserved")) is not int or intent["reserved"] <= 0
                    or intent.get("page_cursor") != call["page_cursor"]
                    or type(outcome.get("charge_usdc_micros")) is not int
                    or outcome["charge_usdc_micros"] < 0
                    or type(outcome.get("economic_delta_usdc_micros")) is not int
                    or outcome["charge_usdc_micros"] != call["charge_usdc_micros"]
                    or outcome["economic_delta_usdc_micros"] != call["economic_delta_usdc_micros"]):
                raise ValueError(error)
            failed |= outcome["state"] == "failed"
        return failed
    except (OSError, UnicodeError, json.JSONDecodeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError(error) from exc


def verify(path):
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_bytes())
    if not isinstance(manifest, dict) or "snapshot_id" not in manifest:
        raise ValueError("manifest must be an object with a snapshot ID")
    unsigned = {key: value for key, value in manifest.items() if key != "snapshot_id"}
    if (manifest["snapshot_id"] != digest(canonical(unsigned))
            or path.name != manifest["snapshot_id"]):
        raise ValueError("snapshot ID mismatch")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 2 or manifest["source"] != "x_search":
        raise ValueError("unsupported snapshot schema or source")
    if manifest.get("degraded") and manifest.get("calls") and "plan" in manifest:
        _verify_receipts(path, manifest["calls"], manifest["budget"]["plan_id"],
                         manifest["receipts_sha256"])
    info = manifest["completeness"]
    if info["gap_detected"] or info["delivered_pages"] != info["planned_pages"]:
        raise ValueError("gap_detected=true: incomplete snapshot")
    if manifest["degraded"]:
        raise ValueError("degraded snapshot")
    calls = manifest["calls"]
    if not calls or len(calls) != info["planned_pages"]:
        raise ValueError("gap_detected=true: call count mismatch")
    vendor = manifest["vendor"]
    if not isinstance(vendor, dict):
        raise ValueError("invalid vendor block")
    name, entry = lookup(url=vendor.get("url"))
    if "name" in vendor and vendor["name"] != name:
        raise ValueError("vendor name mismatch")
    if entry["pin"] == "offer":
        if vendor.get("offer_sha256") != entry["offer_pin"]:
            raise ValueError("vendor offer pin mismatch")
    elif not isinstance(vendor.get("offer_sha256"), str) or not re.fullmatch(
            r"[0-9a-f]{64}", vendor["offer_sha256"]):
        raise ValueError("vendor offer hash missing")
    if (not isinstance(vendor.get("payTo"), str)
            or vendor["payTo"].lower() != entry["pay_to"].lower()):
        raise ValueError("payTo mismatch")
    if vendor.get("network") != entry["network"] or vendor.get("asset") != entry["asset"]:
        raise ValueError("network/asset mismatch")
    posts, seen, seen_ids = [], set(), set()
    cursor = None
    for seq, call in enumerate(calls, 1):
        if call["seq"] != seq or call["page_cursor"] != cursor or cursor in seen:
            raise ValueError("gap_detected=true: non-contiguous cursors")
        seen.add(cursor)
        request_hash = digest(request_url(manifest["query"], cursor, vendor["url"]).encode())
        if call["request_sha256"] != request_hash:
            raise ValueError("request hash mismatch")
        body = gzip.decompress((path / "raw" / f"call-{seq:03}.json.gz").read_bytes())
        if digest(body) != call["body_sha256"] or len(body) != call["body_bytes"]:
            raise ValueError("body hash or length mismatch")
        if not 200 <= call["http_status"] < 300:
            raise ValueError("unsuccessful call")
        amount = call["charge_usdc_micros"]
        delta = call["economic_delta_usdc_micros"]
        if type(amount) is not int or amount != entry["amount"]:
            raise ValueError("call amount != offered price")
        if type(delta) is not int or delta != amount or delta != call["balance_before"] - call["balance_after"]:
            raise ValueError("payment delta mismatch")
        page_posts, cursor = unique_page(body, seen_ids)
        if (cursor is None and seq < len(calls)) or (cursor is not None and cursor in seen):
            raise ValueError("gap_detected=true: invalid next cursor")
        posts.extend(page_posts)
    if info != completeness(len(calls), calls, len(calls), cursor):
        raise ValueError("gap_detected=true: inconsistent completeness")
    raw_posts = (path / "posts.jsonl").read_bytes()
    if digest(raw_posts) != manifest["posts_sha256"] or raw_posts != posts_bytes(posts):
        raise ValueError("posts hash or normalization mismatch")
    total = sum(call["charge_usdc_micros"] for call in calls)
    summary = manifest["budget"]
    if (type(manifest["total_usdc_micros"]) is not int
            or total != manifest["total_usdc_micros"]
            or total > summary["cap"]
            or summary["spent_before"] + total != summary["spent_after"]):
        raise ValueError("budget totals mismatch")
    plan = manifest["plan"]
    if summary["cap"] != plan["cap"]:
        raise ValueError("budget cap does not match plan cap")
    if summary["plan_id"] != plan["plan_id"]:
        raise ValueError("budget plan ID does not match plan ID")
    unsigned_plan = {key: value for key, value in plan.items() if key != "plan_id"}
    if digest(canonical(unsigned_plan)) != plan["plan_id"]:
        raise ValueError("plan ID mismatch")
    if plan["query"] != manifest["query"]:
        raise ValueError("plan query does not match manifest query")
    if plan["planned_pages"] != info["planned_pages"]:
        raise ValueError("plan planned_pages does not match manifest completeness")
    if plan["vendor"] != vendor:
        raise ValueError("plan vendor does not match manifest vendor")
    if plan["armed"] is not True:
        raise ValueError("plan is not armed")
    if plan["offer_amount"] != entry["amount"]:
        raise ValueError("plan offer amount does not match offered price")
    if _verify_receipts(path, calls, summary["plan_id"], manifest["receipts_sha256"]):
        raise ValueError("failed receipt in complete snapshot")
    return manifest
