"""Payment transports with balance-delta reconciliation."""
import json
import re
import subprocess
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


def decode_response(result):
    """Decode the first Bankr result; object bodies lack original byte identity."""
    if result.returncode != 0:
        raise ValueError("bankr call failed")
    try:
        text = result.stdout.decode("utf-8") if isinstance(result.stdout, bytes) else result.stdout
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        decoder = json.JSONDecoder()
        for index in range(len(text)):
            if text[index] != "{":
                continue
            try:
                value, _ = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                continue
            if (isinstance(value, dict) and type(value.get("success")) is bool
                    and type(value.get("status")) is int):
                break
        else:
            raise ValueError("no JSON value in bankr output")
        if value["success"] is not True:
            raise ValueError("invalid or unsuccessful bankr result")
        body = value["response"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif isinstance(body, dict):
            body = json.dumps(body, sort_keys=True, separators=(",", ":"),
                              allow_nan=False).encode("utf-8")
        else:
            raise ValueError("invalid bankr response body")
        return value["status"], body
    except (UnicodeError, KeyError, TypeError) as exc:
        raise ValueError("invalid bankr output") from exc


def bankr_call(url, limit, *, read_balance, decode_response, run=subprocess.run, timeout=120):
    """Call once; exceptions leave spend unknown and retain the reservation."""
    before = read_balance()
    dollars = f"{limit // 1_000_000}.{limit % 1_000_000:06d}"
    result = run(["bankr", "x402", "call", url, "-X", "GET", "--max-payment", dollars,
                  "-y", "--raw"], capture_output=True, check=False, timeout=timeout)
    after = read_balance()
    status, body = decode_response(result)
    return Payment(body, status, before, after)


def live_transport(*, run=subprocess.run, timeout=120, balance_timeout=30):
    """Build a single-attempt Bankr transport; runner injection supports offline tests."""
    def call(url, limit):
        return bankr_call(url, limit,
                          read_balance=lambda: read_usdc_micros(run=run, timeout=balance_timeout),
                          decode_response=decode_response, run=run, timeout=timeout)
    return call
