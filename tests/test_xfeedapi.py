import base64
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

import cli
import offers
import snapshot

FIXTURES = Path(__file__).parent / "fixtures"
ONDO = FIXTURES / "xfeedapi-offer-ondo.b64"
X402 = FIXTURES / "xfeedapi-offer-x402.b64"
BODY = FIXTURES / "xfeedapi-search-response.json"
# Written by the pre-registry code (338b5db): its vendor block has no "name" key.
OLD_SNAPSHOT = (FIXTURES / "old-format-snapshot"
                / "f53ef8012b19c2c7d738ff343b2d4a236adb3dc5b05b9d09bd3ce88f3ae0b3c4")
QUERY = "$ONDO -is:retweet"
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


def plan(query=QUERY, pages=1, header=ONDO, vendor="xfeedapi", armed=True):
    offer = cli.read_offer(header, query, vendor)
    return cli.make_plan(query, pages, pages * offer.amount, offer, armed), offer


def reencode(challenge):
    return base64.b64encode(json.dumps(challenge).encode())


def altered(header, change):
    challenge = json.loads(base64.b64decode(header.read_bytes()))
    change(challenge)
    return reencode(challenge)


def test_xfeedapi_plan_fetch_verify(tmp_path):
    armed, offer = plan()
    assert offer.amount == 8000
    assert armed["vendor"]["name"] == "xfeedapi"
    assert armed["vendor"]["payTo"] == "0x370a27f46fe20a3a5fb6e8259d87f3f28efd1a64"
    path = cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount),
                     tmp_path, now=NOW)
    manifest = snapshot.verify(path)
    assert manifest["vendor"]["name"] == "xfeedapi"
    assert manifest["total_usdc_micros"] == 8000
    assert manifest["calls"][0]["charge_usdc_micros"] == 8000
    assert manifest["completeness"]["classification"] == "bounded"
    assert len((path / "posts.jsonl").read_bytes().splitlines()) == 20


def test_cli_plan_defaults_to_xfeedapi(capsys):
    assert cli.main(["plan", "--header", str(ONDO), "--query", QUERY,
                     "--pages", "1", "--arm"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["vendor"]["name"] == "xfeedapi"
    assert planned["offer_amount"] == 8000


def test_vendor_shaped_body_parses_with_existing_parser():
    posts, cursor = cli.x_search.page(BODY.read_bytes())
    assert len(posts) == 20
    assert cursor and cursor == json.loads(BODY.read_bytes())["next_cursor"]


@pytest.mark.parametrize(("change", "error"), [
    (lambda challenge: challenge["accepts"][0].update(payTo="0x" + "1" * 40), "payTo"),
    (lambda challenge: challenge["accepts"][0].update(amount="9000"), "amount"),
    (lambda challenge: challenge["resource"].update(
        url=cli.x_search.request_url("other query", None,
                                     offers.VENDORS["xfeedapi"]["base_url"])), "resource"),
])
def test_xfeedapi_field_pin_rejects(change, error):
    header = altered(ONDO, change)
    with pytest.raises(offers.RouteDead, match=error):
        offers.decode(header, QUERY)


def test_same_query_probes_are_stable():
    assert offers.decode(ONDO.read_bytes(), QUERY) == offers.decode(ONDO.read_bytes(), QUERY)


def test_fetch_rejects_altered_plan_vendor(tmp_path):
    armed, offer = plan()
    armed = dict(armed, vendor={**armed["vendor"], "payTo": offers.OFFER_PAY_TO})
    with pytest.raises(ValueError, match="ROUTE_DEAD"):
        cli.fetch(armed, offer, pytest.fail, tmp_path, now=NOW)
    assert list(tmp_path.iterdir()) == []


def test_old_format_snapshot_still_verifies(tmp_path):
    target = tmp_path / OLD_SNAPSHOT.name
    shutil.copytree(OLD_SNAPSHOT, target)
    manifest = snapshot.verify(target)
    assert manifest["snapshot_id"] == OLD_SNAPSHOT.name
    assert manifest["schema_version"] == 2
    assert "name" not in manifest["vendor"]
    assert manifest["completeness"]["classification"] == "bounded"
    assert manifest["vendor"]["url"] == offers.VENDORS["twitterapi"]["base_url"]


def test_xfeedapi_manifest_with_old_payto_rejected(tmp_path):
    armed, offer = plan()
    path = cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount),
                     tmp_path, now=NOW)
    manifest = snapshot.verify(path)
    del manifest["snapshot_id"]
    manifest["vendor"]["payTo"] = offers.OFFER_PAY_TO
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest) + b"\n")
    with pytest.raises(ValueError, match="payTo mismatch"):
        snapshot.verify(forged)


def test_manifest_vendor_name_must_match_url(tmp_path):
    armed, offer = plan()
    path = cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount),
                     tmp_path, now=NOW)
    manifest = snapshot.verify(path)
    del manifest["snapshot_id"]
    manifest["vendor"]["name"] = "twitterapi"
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest) + b"\n")
    with pytest.raises(ValueError, match="vendor name mismatch"):
        snapshot.verify(forged)


def test_unknown_vendor_rejected(tmp_path):
    armed, offer = plan()
    path = cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount),
                     tmp_path, now=NOW)
    manifest = snapshot.verify(path)
    del manifest["snapshot_id"]
    manifest["vendor"]["url"] = "https://unknown.example/v1"
    manifest["snapshot_id"] = snapshot.digest(snapshot.canonical(manifest))
    forged = path.with_name(manifest["snapshot_id"])
    shutil.copytree(path, forged)
    (forged / "manifest.json").write_bytes(snapshot.canonical(manifest) + b"\n")
    with pytest.raises(ValueError, match="unknown vendor"):
        snapshot.verify(forged)
