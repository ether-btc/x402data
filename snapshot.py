"""Publish immutable snapshots and verify them before consumption."""
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from ledger import sync_directory
from offers import NETWORK, OFFER_AMOUNT, OFFER_PAY_TO, OFFER_PIN, USDC
from sources.x_search import page, request_url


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


def completeness(planned, calls, delivered):
    return dict(planned_pages=planned, delivered_pages=delivered,
                first_cursor=calls[0]["page_cursor"] if calls else None,
                last_cursor=calls[-1]["page_cursor"] if calls else None,
                gap_detected=delivered != planned)


def existing(root, plan_id):
    for path in sorted(Path(root).glob("x_search/*/*/manifest.json")):
        if path.parent.name.startswith("."):
            continue
        if json.loads(path.read_bytes())["budget"]["plan_id"] == plan_id:
            return path.parent
    return None


def _write(path, raw):
    with path.open("wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def publish(root, date, manifest, posts, bodies, receipts):
    previous = existing(root, manifest["budget"]["plan_id"])
    if previous is not None:
        return previous
    post_data = posts_bytes(posts)
    document = {**manifest, "posts_sha256": digest(post_data)}
    document["snapshot_id"] = digest(canonical(document))
    parent = Path(root) / "x_search" / date
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / document["snapshot_id"]
    staging = Path(tempfile.mkdtemp(prefix=".tmp-", dir=parent))
    try:
        (staging / "raw").mkdir()
        (staging / "receipts").mkdir()
        for seq, body in enumerate(bodies, 1):
            _write(staging / "raw" / f"call-{seq:03}.json.gz", gzip.compress(body, mtime=0))
        _write(staging / "receipts/payments.jsonl", jsonl(receipts))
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


def _verify_receipts(path, calls):
    error = "receipts do not reconcile with calls"
    expected = {call["seq"]: call["amount_usdc_micros"] for call in calls}
    settled = {}
    try:
        with (path / "receipts/payments.jsonl").open("rb") as stream:
            for line in stream:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(error)
                if row.get("state") == "started" and "seq" not in row:
                    continue
                seq = row.get("seq")
                if type(seq) is not int or seq not in expected:
                    raise ValueError(error)
                if row.get("state") == "settled":
                    amount = row.get("amount")
                    if seq in settled or type(amount) is not int or amount != expected[seq]:
                        raise ValueError(error)
                    settled[seq] = amount
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(error) from exc
    if settled != expected:
        raise ValueError(error)


def verify(path):
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_bytes())
    unsigned = {key: value for key, value in manifest.items() if key != "snapshot_id"}
    if (manifest["snapshot_id"] != digest(canonical(unsigned))
            or path.name != manifest["snapshot_id"]):
        raise ValueError("snapshot ID mismatch")
    if manifest["schema_version"] != 1 or manifest["source"] != "x_search":
        raise ValueError("unsupported snapshot schema or source")
    info = manifest["completeness"]
    if info["gap_detected"] or info["delivered_pages"] != info["planned_pages"]:
        raise ValueError("gap_detected=true: incomplete snapshot")
    if manifest["degraded"]:
        raise ValueError("degraded snapshot")
    calls = manifest["calls"]
    if not calls or len(calls) != info["planned_pages"]:
        raise ValueError("gap_detected=true: call count mismatch")
    vendor = manifest["vendor"]
    if vendor.get("offer_sha256") != OFFER_PIN:
        raise ValueError("vendor offer pin mismatch")
    if vendor.get("payTo") != OFFER_PAY_TO:
        raise ValueError("payTo mismatch")
    if vendor.get("network") != NETWORK or vendor.get("asset") != USDC:
        raise ValueError("network/asset mismatch")
    posts, seen = [], set()
    cursor = None
    for seq, call in enumerate(calls, 1):
        if call["seq"] != seq or call["page_cursor"] != cursor or cursor in seen:
            raise ValueError("gap_detected=true: non-contiguous cursors")
        seen.add(cursor)
        request_hash = digest(request_url(manifest["query"], cursor).encode())
        if call["request_sha256"] != request_hash:
            raise ValueError("request hash mismatch")
        body = gzip.decompress((path / "raw" / f"call-{seq:03}.json.gz").read_bytes())
        if digest(body) != call["body_sha256"] or len(body) != call["body_bytes"]:
            raise ValueError("body hash or length mismatch")
        if not 200 <= call["http_status"] < 300:
            raise ValueError("unsuccessful call")
        amount = call["amount_usdc_micros"]
        if type(amount) is not int or amount != OFFER_AMOUNT:
            raise ValueError("call amount != offered price")
        if amount != call["balance_before"] - call["balance_after"]:
            raise ValueError("payment delta mismatch")
        page_posts, cursor = page(body)
        if (cursor is None and seq < len(calls)) or (cursor is not None and cursor in seen):
            raise ValueError("gap_detected=true: invalid next cursor")
        posts.extend(page_posts)
    if info != completeness(len(calls), calls, len(calls)):
        raise ValueError("gap_detected=true: inconsistent completeness")
    raw_posts = (path / "posts.jsonl").read_bytes()
    if digest(raw_posts) != manifest["posts_sha256"] or raw_posts != posts_bytes(posts):
        raise ValueError("posts hash or normalization mismatch")
    total = len(calls) * OFFER_AMOUNT
    summary = manifest["budget"]
    if (type(manifest["total_usdc_micros"]) is not int
            or total != manifest["total_usdc_micros"]
            or total > summary["cap"]
            or summary["spent_before"] + total != summary["spent_after"]):
        raise ValueError("budget totals mismatch")
    _verify_receipts(path, calls)
    return manifest
