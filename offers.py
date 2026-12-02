"""Decode and pin the exact bytes of an x402 payment challenge."""
import base64
import hashlib
import json
from dataclasses import dataclass

NETWORK = "eip155:8453"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


class RouteDead(ValueError):
    pass


@dataclass(frozen=True)
class Offer:
    vendor: dict
    amount: int


def decode(header, url, pinned_sha256):
    try:
        raw = base64.b64decode(header.strip(), validate=True)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != pinned_sha256:
            raise ValueError("offer hash differs from pin")
        challenge = json.loads(raw)
        if challenge["x402Version"] != 2 or challenge["resource"]["url"] != url:
            raise ValueError("unexpected challenge version or resource")
        options = [
            entry for entry in challenge["accepts"]
            if entry["scheme"] == "exact" and entry["network"] == NETWORK
            and entry["asset"].lower() == USDC.lower()
        ]
        entry, = options
        amount = entry["amount"]
        recipient = entry["payTo"]
        if not isinstance(amount, str) or not amount.isascii() or not amount.isdecimal():
            raise ValueError("invalid amount")
        if int(amount) <= 0 or len(recipient) != 42 or not recipient.startswith("0x"):
            raise ValueError("invalid amount or recipient")
        int(recipient[2:], 16)
        return Offer(dict(url=url, network=NETWORK, asset=USDC, payTo=recipient,
                          offer_sha256=digest), int(amount))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RouteDead(f"ROUTE_DEAD: {exc}") from exc
