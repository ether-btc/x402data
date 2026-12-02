import base64
import gzip
import json
from datetime import datetime, timezone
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
    manifest = dict(schema_version=1, source="x_search",
                    completeness=snapshot.completeness(8, calls, 7),
                    degraded=True, budget={"plan_id": "missing-seven"})
    path = snapshot.publish(tmp_path, "2026-12-02", manifest, [], [], [])
    with pytest.raises(ValueError, match="gap_detected=true"):
        snapshot.verify(path)


def test_cursor_dedup_and_republish(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    last = tmp_path / "last.json"
    last.write_text(json.dumps({**recorded, "has_next_page": False, "next_cursor": ""}))
    path = run(tmp_path, "two pages", [BODY, last])
    verified = snapshot.verify(path)
    assert verified["calls"][1]["page_cursor"] == recorded["next_cursor"]
    assert verified["total_usdc_micros"] == 6000
    assert len((path / "posts.jsonl").read_bytes().splitlines()) == 1
    assert gzip.decompress((path / "raw/call-001.json.gz").read_bytes()) == BODY.read_bytes()
    single = snapshot.verify(run(tmp_path, "one page", [BODY]))
    assert single["posts_sha256"] == verified["posts_sha256"]
    armed, offer = plan("two pages", 2)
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
                        "--max-payment", "0.003000"]
        return b"Paid $99"

    result = bankr_call("https://example.test", 3000, read_balance=lambda: next(balances),
                        decode_response=lambda display: (200, b'{"ok":true}'), run=runner)
    assert result.amount == 3000
    assert result.body == b'{"ok":true}'


def test_fetch_stops_at_planned_pages(tmp_path):
    armed, offer = plan(pages=3)
    calls = []

    def transport(url, limit):
        calls.append(url)
        body = json.dumps(dict(tweets=[], has_next_page=True,
                               next_cursor=str(len(calls)))).encode()
        return Payment(body, 200, 3000, 0)

    path = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert len(calls) == 3
    assert snapshot.verify(path)["completeness"]["delivered_pages"] == 3


def test_verify_rejects_non_contiguous_cursors(tmp_path):
    recorded = json.loads(BODY.read_bytes())
    last = tmp_path / "last.json"
    last.write_text(json.dumps({**recorded, "has_next_page": False, "next_cursor": ""}))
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
        call = dict(original["calls"][0], amount_usdc_micros=amount,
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


def test_verify_rejects_unreconciled_receipts(tmp_path):
    published = run(tmp_path, "receipts", [BODY])
    path = published / "receipts/payments.jsonl"
    started, intent, settled = map(json.loads, path.read_bytes().splitlines())
    for receipts in [
        [started, intent],
        [started, intent, dict(settled, amount=12345)],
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
    assert failure["amount"] is None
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
