import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import cli
import ledger
import offers
import pay
import wallet
from test_phase1 import BODY, HEADER, NOW, plan

FIXTURES = Path(__file__).parent / "fixtures"
XF_HEADER = FIXTURES / "xfeedapi-offer-ondo.b64"
XF_BODY = FIXTURES / "xfeedapi-search-response.json"
XF_QUERY = "$ONDO -is:retweet"


def xplan(query=XF_QUERY, pages=1, armed=True):
    offer = cli.read_offer(XF_HEADER, query, "xfeedapi")
    return cli.make_plan(query, pages, pages * offer.amount, offer, armed), offer


def result(stdout, code=0):
    return SimpleNamespace(stdout=stdout, returncode=code)


def portfolio(balance="2.646392", address=offers.USDC.lower()):
    return "loading...\n" + json.dumps({"balances": {"base": {"tokenBalances": [
        {"address": address, "balance": balance}]}}})


def test_raw_string_and_object_response():
    raw = '\x1b[32mloading...\x1b[0m\n' + json.dumps(
        {"success": True, "status": 200, "response": ' {"z": 1}\n'})
    assert pay.decode_response(result(raw.encode())) == (200, b' {"z": 1}\n', None)
    raw = json.dumps({"success": True, "status": 503, "response": {"z": 1, "a": "é"}})
    assert pay.decode_response(result(raw)) == (503, b'{"a":"\\u00e9","z":1}', None)


def test_raw_skips_preamble_values():
    raw = ('loading 42 items\n{"message":"starting"}\n'
           '{"success":true,"status":200,"response":"ok"}')
    assert pay.decode_response(result(raw)) == (200, b"ok", None)


def test_portfolio_trailing_text():
    raw = portfolio() + "\nportfolio loaded"
    assert wallet.read_usdc_micros(run=lambda *a, **k: result(raw)) == 2646392


@pytest.mark.parametrize("raw", [
    '{"success":false,"status":200,"response":"ok"}',
    '{"success":true,"status":true,"response":"ok"}',
    'not json',
])
def test_raw_failure(raw):
    with pytest.raises(ValueError):
        pay.decode_response(result(raw))


def test_portfolio_preamble_and_address():
    def run(argv, **kwargs):
        assert argv == ["bankr", "wallet", "portfolio", "--json"]
        assert kwargs["timeout"] == 30
        return result(portfolio().encode())
    assert wallet.read_usdc_micros(run=run) == 2646392


def test_portfolio_nested_real_shape():
    entry = {"address": offers.USDC.upper(), "network": "base",
             "token": {"balance": "2.646392", "balanceUSD": 2.646392,
                       "bankrDeployed": False, "whitelisted": False,
                       "userAcquired": True}}
    raw = json.dumps({"balances": {"base": {"tokenBalances": [entry]}}})
    assert wallet.read_usdc_micros(run=lambda *a, **k: result(raw)) == 2646392


def test_portfolio_mixed_shapes():
    entries = [{"address": "0xdead", "balance": "100"},
               {"address": offers.USDC, "token": {"balance": "2.646392"}}]
    raw = json.dumps({"balances": {"base": {"tokenBalances": entries}}})
    assert wallet.read_usdc_micros(run=lambda *a, **k: result(raw)) == 2646392


@pytest.mark.parametrize("entries", [
    [{"address": offers.USDC, "token": {}}],
    [{"address": offers.USDC, "token": {"balance": 2}}],
    [{"address": offers.USDC, "token": {"balance": "-1"}}],
    [{"address": offers.USDC, "token": {"balance": "0.0000001"}}],
    [{"address": offers.USDC, "balance": "1"},
     {"address": offers.USDC.lower(), "token": {"balance": "2"}}],
])
def test_portfolio_invalid_entries(entries):
    raw = json.dumps({"balances": {"base": {"tokenBalances": entries}}})
    with pytest.raises(ValueError):
        wallet.read_usdc_micros(run=lambda *a, **k: result(raw))


@pytest.mark.parametrize("raw", [
    portfolio(address="0xdead"), portfolio("-1"), portfolio("not-a-number"),
    portfolio("0.0000001"), portfolio("NaN"), '{"balances":{}}', 'no json',
])
def test_portfolio_invalid(raw):
    with pytest.raises(ValueError):
        wallet.read_usdc_micros(run=lambda *a, **k: result(raw))


@pytest.mark.parametrize("timeout", [True, False])
def test_portfolio_command_failure(timeout):
    def run(*args, **kwargs):
        if timeout:
            raise subprocess.TimeoutExpired(args[0], 30)
        return result(portfolio(), 1)
    with pytest.raises(ValueError):
        wallet.read_usdc_micros(run=run)


def test_live_transport_argv_and_balance_delta():
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1] == "wallet":
            return result(portfolio("2.646392" if len(calls) == 1 else "2.643392"))
        return result(json.dumps({"success": True, "status": 200,
                                  "response": BODY.read_text(),
                                  "paymentMade": {"amountUsd": "99", "network": "base"}}))
    payment = pay.live_transport(run=run)("https://example.test", 3000)
    assert calls[1][0] == ["bankr", "x402", "call", "https://example.test", "-X", "GET",
                           "--max-payment", "0.003000", "-y", "--raw"]
    assert calls[1][1] == {"capture_output": True, "check": False, "timeout": 120}
    assert payment.amount == 3000
    assert payment.body == BODY.read_bytes()
    assert len(calls) == 3


def test_live_cli_refuses_mixed_and_unarmed(tmp_path, capsys, monkeypatch):
    draft, _ = xplan(armed=False)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(draft))
    monkeypatch.setattr(pay, "live_transport", lambda: lambda *args: pytest.fail("paid call"))
    base = ["--state", str(tmp_path / "state"), "fetch", "--header", str(XF_HEADER), str(path)]
    with pytest.raises(SystemExit) as mixed:
        cli.main(base + ["--live", "--fixture-body", str(XF_BODY)])
    assert mixed.value.code == 2
    with pytest.raises(SystemExit) as unarmed:
        cli.main(base + ["--live"])
    assert unarmed.value.code == 1
    assert "unarmed" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_live_cli_refuses_retired_vendor(tmp_path, capsys, monkeypatch):
    armed, _ = plan()
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(armed))
    monkeypatch.setattr(pay, "live_transport",
                        lambda: pytest.fail("transport built for a retired vendor"))
    state = tmp_path / "state"
    with pytest.raises(SystemExit) as failure:
        cli.main(["--state", str(state), "fetch", "--header", str(HEADER), str(path), "--live"])
    assert failure.value.code == 1
    assert "ROUTE_DEAD: vendor retired" in capsys.readouterr().err
    assert not state.exists()


@pytest.mark.parametrize("retired_header", [True, False])
@pytest.mark.parametrize("change", [
    {"name": None}, {"name": 5}, {"name": ["twitterapi"]}, {"url": None}, {"url": 5}, {"url": []},
    {"url": "slash"}, {"url": "upper"}, {"url": "other"}, {"extra": 1}, "nameless", "nameless-slash",
])
def test_live_cli_never_builds_transport_for_odd_vendor(
        change, retired_header, tmp_path, capsys, monkeypatch):
    armed, _ = plan() if retired_header else xplan()
    header = HEADER if retired_header else XF_HEADER
    vendor = dict(armed["vendor"])
    urls = {"slash": vendor["url"] + "/", "upper": vendor["url"].upper(),
            "other": offers.VENDORS["xfeedapi" if retired_header else "twitterapi"]["base_url"]}
    if isinstance(change, str):
        del vendor["name"]
        if change == "nameless-slash":
            vendor["url"] = urls["slash"]
    else:
        vendor.update({key: urls.get(value, value) if isinstance(value, str) else value
                       for key, value in change.items()})
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({**armed, "vendor": vendor}))
    monkeypatch.setattr(pay, "live_transport", lambda: pytest.fail("transport built"))
    state = tmp_path / "state"
    with pytest.raises(SystemExit) as failure:
        cli.main(["--state", str(state), "fetch", "--header", str(header), str(path), "--live"])
    assert failure.value.code == 1
    assert "ROUTE_DEAD" in capsys.readouterr().err
    assert not state.exists()


def test_live_transport_pauses_between_calls_only():
    events = []
    def run(argv, **kwargs):
        events.append(argv[1])
        return result(portfolio() if argv[1] == "wallet" else
                      json.dumps({"success": True, "status": 200, "response": "{}"}))
    transport = pay.live_transport(run=run, sleep=lambda seconds: events.append(seconds))
    for _ in range(3):
        transport("https://example.invalid", 8000)
    one = ["wallet", "x402", "wallet"]
    assert events == one + [15] + one + [15] + one


def test_transport_reason_survives_odd_output(tmp_path, monkeypatch):
    import io
    def run(argv, **kwargs):
        if argv[1] == "wallet":
            return result(portfolio())
        return SimpleNamespace(stdout="", stderr=b"\xff\xfe error \xc3\xb6", returncode=1)
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
    monkeypatch.setattr("sys.stderr", stream)
    armed, offer = xplan()
    path = cli.fetch(armed, offer, pay.live_transport(run=run), tmp_path, now=NOW)
    assert json.loads((path / "manifest.json").read_bytes())["degraded"]
    stream.flush()
    text = stream.buffer.getvalue().decode("ascii")
    assert text.startswith("page 1 transport failed: ValueError: ")
    assert r"\ufffd" in text and r"\xf6" in text


def test_transport_reason_broken_stderr_still_records_failure(tmp_path, monkeypatch):
    import io
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    stream.close()
    monkeypatch.setattr("sys.stderr", stream)
    def run(argv, **kwargs):
        if argv[1] == "wallet":
            return result(portfolio())
        return SimpleNamespace(stdout="", stderr="boom", returncode=1)
    armed, offer = xplan()
    path = cli.fetch(armed, offer, pay.live_transport(run=run), tmp_path, now=NOW)
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["degraded"] and "calls" in manifest


def test_decode_response_missing_streams_is_value_error():
    with pytest.raises(ValueError, match="bankr call failed: rc=1"):
        pay.decode_response(SimpleNamespace(returncode=1))


@pytest.mark.parametrize(("reply", "code", "stderr", "expected"), [
    ("", 1, "\x1b[31mAPI error (502): upstream gone\x1b[0m", "rc=1 API error (502): upstream gone"),
    ("no stderr text", 3, "", "rc=3 no stderr text"),
    ('{"success":false,"status":503,"response":"try later"}', 0, "", "status=503"),
])
def test_transport_failure_reason_is_reported(tmp_path, capsys, reply, code, stderr, expected):
    def run(argv, **kwargs):
        if argv[1] == "wallet":
            return result(portfolio())
        return SimpleNamespace(stdout=reply, stderr=stderr, returncode=code)
    armed, offer = xplan()
    path = cli.fetch(armed, offer, pay.live_transport(run=run), tmp_path, now=NOW)
    assert json.loads((path / "manifest.json").read_bytes())["degraded"]
    message = capsys.readouterr().err
    assert message.startswith("page 1 transport failed: ValueError: ")
    assert expected in message


def test_live_failure_retains_reservation_and_weekly_cap(tmp_path):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "wallet":
            return result(portfolio())
        return result('{"success":false,"status":500,"response":"error"}')
    transport = pay.live_transport(run=run, pause=0)
    for query in ("one", "two", "three"):
        armed, offer = plan(query)
        path = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
        manifest = json.loads((path / "manifest.json").read_bytes())
        assert manifest["degraded"]
        receipt = json.loads((path / "receipts/payments.jsonl").read_text().splitlines()[-1])
        assert receipt["economic_delta_usdc_micros"] is None
        assert receipt["charge_usdc_micros"] == 3000
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        assert ledger.spent(ledger.rows(stream)) == 9000
    armed, offer = plan("four")
    with pytest.raises(ValueError, match="weekly fetch limit"):
        cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert len(calls) == 13


def test_live_cli_fetch_and_offer_pin(tmp_path, monkeypatch, capsys):
    armed, offer = xplan()
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(armed))
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "wallet":
            return result(portfolio("2.638392" if len(calls) > 3 else "2.646392"))
        return result(json.dumps({"success": True, "status": 200, "response": XF_BODY.read_text()}))
    pay_transport = pay.live_transport(run=run)
    monkeypatch.setattr(pay, "live_transport", lambda: pay_transport)
    base = ["--state", str(tmp_path / "state"), "fetch", "--header", str(XF_HEADER), str(path), "--live"]
    assert cli.main(base) == 0
    assert (tmp_path / "state") in Path(capsys.readouterr().out.strip()).parents
    paid = [argv for argv in calls if argv[1] == "x402"]
    assert len(paid) == 1
    assert paid[0][7] == "0.008000"
    altered = {**armed, "offer_amount": offer.amount + 1}
    path.write_text(json.dumps(altered))
    with pytest.raises(SystemExit) as failure:
        cli.main(base)
    assert failure.value.code == 1
    assert len(calls) == 4
 

def test_replay_skips_failing_precheck(tmp_path):
    armed, offer = plan()
    published = cli.fetch(armed, offer, cli.fixture_transport([BODY], offer.amount),
                          tmp_path, now=NOW)
    journal = (tmp_path / "ledger.jsonl").read_bytes()

    def failing_precheck():
        raise ValueError("balance unavailable")

    def transport(*args):
        pytest.fail("replay must not call transport")

    transport.precheck = failing_precheck
    assert cli.fetch(armed, offer, transport, tmp_path, now=NOW) == published
    assert (tmp_path / "ledger.jsonl").read_bytes() == journal


def test_precheck_failure_then_success(tmp_path):
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            return result("", 1)
        if argv[1] == "wallet":
            return result(portfolio("2.643392" if len(calls) == 5 else "2.646392"))
        return result(json.dumps({"success": True, "status": 200, "response": BODY.read_text()}))
    armed, offer = plan()
    transport = pay.live_transport(run=run)
    with pytest.raises(ValueError, match="BALANCE_UNREADABLE"):
        cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "snapshots").exists()
    cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    with ledger.locked(tmp_path / "ledger.jsonl") as stream:
        assert cli._weekly_fetches(ledger.rows(stream), NOW) == 1


@pytest.mark.parametrize(("claim", "fresh", "failure", "reads"), [
    ("0.003", 7000, None, 3),
    (None, 10000, "PAYMENT_REJECTED", 2),
    ("0.003", 10000, "PAYMENT_REJECTED", 3),
])
def test_stale_balance_reconciliation(claim, fresh, failure, reads):
    balances = iter([10000, 10000, fresh])
    count = []
    def read_balance():
        count.append(1)
        return next(balances)
    calls = []
    def run(*args, **kwargs):
        calls.append(1)
        return result(json.dumps({"success": True, "status": 200, "response": "ok",
                                  "paymentMade": {"amountUsd": claim} if claim else None}))
    payment = pay.bankr_call("https://example.test", 3000, read_balance=read_balance,
                             decode_response=pay.decode_response, run=run, sleep=lambda _: None)
    assert cli._failure(payment, 3000, 3000) == failure
    assert len(count) == reads
    assert len(calls) == 1


def test_last_result_body_stored(tmp_path):
    armed, offer = plan()
    balances = iter([10000, 7000])
    raw = json.dumps({"success": True, "status": 200, "response": "decoy"}) + "\n" + json.dumps(
        {"success": True, "status": 200, "response": BODY.read_text(),
         "paymentMade": {"amountUsd": "0.003"}})
    def transport(url, limit):
        return pay.bankr_call(url, limit, read_balance=lambda: next(balances),
                              decode_response=pay.decode_response, run=lambda *a, **k: result(raw))
    path = cli.fetch(armed, offer, transport, tmp_path, now=NOW)
    manifest = json.loads((path / "manifest.json").read_bytes())
    assert manifest["calls"][0]["body_sha256"] == __import__("hashlib").sha256(BODY.read_bytes()).hexdigest()


def test_trailing_zero_balance():
    assert wallet.read_usdc_micros(run=lambda *a, **k: result(portfolio("2.6463920"))) == 2646392


def test_live_requires_explicit_state(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["fetch", "--header", str(HEADER), str(tmp_path / "plan"), "--live"])
    assert "--live requires an explicit --state" in capsys.readouterr().err
