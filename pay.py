"""Payment transports with balance-delta reconciliation."""
import json
import re
import subprocess
import time
from decimal import Decimal, DecimalException
from dataclasses import dataclass

from wallet import read_usdc_micros


@dataclass(frozen=True)
class Payment:
    body: bytes
    status: int
    balance_before: int
    balance_after: int

    @property
    def amount(self):
        return self.balance_before - self.balance_after


def _tail(value, size=300):
    """Printable end of a Bankr output stream, for error messages only."""
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value or "")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    return " ".join(text.split())[-size:]


def decode_response(result):
    """Decode the last Bankr result; object bodies lack original byte identity."""
    if result.returncode != 0:
        tail = _tail(getattr(result, "stderr", "")) or _tail(getattr(result, "stdout", ""))
        raise ValueError(f"bankr call failed: rc={result.returncode} {tail}")
    try:
        text = result.stdout.decode("utf-8") if isinstance(result.stdout, bytes) else result.stdout
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        decoder = json.JSONDecoder()
        value = None
        index = 0
        while index < len(text):
            if text[index] != "{":
                index += 1
                continue
            try:
                candidate, end = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                index += 1
                continue
            if (isinstance(candidate, dict) and type(candidate.get("success")) is bool
                    and type(candidate.get("status")) is int):
                value = candidate
            index = end
        if value is None:
            raise ValueError("no JSON value in bankr output")
        if value["success"] is not True:
            response = value.get("response")
            shown = _tail(response) if isinstance(response, str) else type(response).__name__
            raise ValueError(f"invalid or unsuccessful bankr result: status={value['status']} "
                             f"response={shown}")
        body = value["response"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif isinstance(body, dict):
            body = json.dumps(body, sort_keys=True, separators=(",", ":"),
                              allow_nan=False).encode("utf-8")
        else:
            raise ValueError("invalid bankr response body")
        claim = None
        if "paymentMade" in value and value["paymentMade"] is not None:
            payment = value["paymentMade"]
            if not isinstance(payment, dict):
                raise ValueError("invalid payment claim")
            if "amountUsd" in payment:
                amount = Decimal(str(payment["amountUsd"]))
                micros = amount * 1_000_000
                if not amount.is_finite() or micros != micros.to_integral_value():
                    raise ValueError("invalid payment claim")
                claim = int(micros)
        return value["status"], body, claim
    except (UnicodeError, KeyError, TypeError, DecimalException) as exc:
        raise ValueError("invalid bankr output") from exc


def bankr_call(url, limit, *, read_balance, decode_response, run=subprocess.run, timeout=120,
               sleep=time.sleep):
    """Call once; exceptions leave spend unknown and retain the reservation."""
    before = read_balance()
    dollars = f"{limit // 1_000_000}.{limit % 1_000_000:06d}"
    result = run(["bankr", "x402", "call", url, "-X", "GET", "--max-payment", dollars,
                  "-y", "--raw"], capture_output=True, check=False, timeout=timeout)
    after = read_balance()
    status, body, claim = decode_response(result)
    if before - after <= 0 and type(claim) is int and claim > 0:
        sleep(2)
        after = read_balance()
    return Payment(body, status, before, after)


def live_transport(*, run=subprocess.run, timeout=120, balance_timeout=30, pause=15,
                   sleep=time.sleep):
    """Build a single-attempt Bankr transport; runner injection supports offline tests.

    Waits `pause` seconds before every call after the first. On 2026-12-23 a second payment sent
    seconds after the first failed uncharged; the same page succeeded later. Cause unproven.
    """
    used = False

    def precheck():
        return read_usdc_micros(run=run, timeout=balance_timeout)

    def call(url, limit):
        nonlocal used
        if used:
            sleep(pause)
        used = True
        return bankr_call(url, limit, read_balance=precheck,
                          decode_response=decode_response, run=run, timeout=timeout)
    call.precheck = precheck
    return call
