"""Decode and pin an x402 payment challenge against a vendor registry."""
import base64
import hashlib
import json
import re
from dataclasses import dataclass

from sources.x_search import request_url

NETWORK = "eip155:8453"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"

# twitterapi.io is discontinued (HTTP 410 since 2026-12-19) and kept only to verify
# snapshots published while it was live. XFeedAPI is the current default.
TWITTERAPI_URL = "https://api.twitterapi.io/x402/twitter/tweet/advanced_search"
XFEEDAPI_URL = "https://api.xfeedapi.com/twitter/tweet/advanced_search"
OFFER_PIN = "5a96b069a90ab86393efaf35c5950075fa074501bc90f1b3c552e189d0fc03c2"
OFFER_AMOUNT = 3000
OFFER_PAY_TO = "0xf08e0d1dC12420E22122e630e5bD4B2A1d2B43B2"
DEFAULT_VENDOR = "xfeedapi"

VENDORS = {
    "twitterapi": dict(base_url=TWITTERAPI_URL, network=NETWORK, asset=USDC,
                       pay_to=OFFER_PAY_TO, amount=OFFER_AMOUNT, pin="offer",
                       offer_pin=OFFER_PIN, retired=True),
    "xfeedapi": dict(base_url=XFEEDAPI_URL, network=NETWORK, asset=USDC,
                     pay_to="0x370a27f46fe20a3a5fb6e8259d87f3f28efd1a64",
                     amount=8000, pin="fields", retired=False),
}


class RouteDead(ValueError):
    pass


@dataclass(frozen=True)
class Offer:
    vendor: dict
    amount: int


def lookup(name=None, url=None):
    """Resolve a registry entry by vendor name or by base URL. Returns (name, entry)."""
    if name is not None:
        entry = VENDORS.get(name)
        if entry is None:
            raise ValueError(f"unknown vendor: {name}")
        return name, entry
    matches = [(known, entry) for known, entry in VENDORS.items()
               if entry["base_url"] == url]
    if len(matches) != 1:
        raise ValueError(f"unknown vendor: {url}")
    return matches[0]


def decode(header, query=None, vendor_name=None):
    try:
        raw = base64.b64decode(header.strip(), validate=True)
        digest = hashlib.sha256(raw).hexdigest()
        challenge = json.loads(raw)
        if type(challenge["x402Version"]) is not int or challenge["x402Version"] != 2:
            raise ValueError("unexpected challenge version")
        resource = challenge["resource"]["url"]
        name, entry = lookup(name=vendor_name, url=resource.split("?", 1)[0])
        options = [
            option for option in challenge["accepts"]
            if option["scheme"] == "exact" and option["network"] == entry["network"]
            and option["asset"].lower() == entry["asset"].lower()
        ]
        option, = options
        amount = option["amount"]
        recipient = option["payTo"]
        if not isinstance(amount, str) or not amount.isascii() or not amount.isdecimal():
            raise ValueError("invalid amount")
        if (int(amount) <= 0 or not re.fullmatch(r"0x[0-9a-fA-F]{40}", recipient)
                or int(recipient[2:], 16) == 0):
            raise ValueError("invalid amount or recipient")
        if entry["pin"] == "offer":
            if digest != entry["offer_pin"]:
                raise ValueError("offer hash differs from pin")
            if resource != entry["base_url"]:
                raise ValueError("unexpected challenge resource")
        else:
            if query is None:
                from urllib.parse import parse_qs, urlsplit
                values = parse_qs(urlsplit(resource).query, keep_blank_values=True).get("query")
                if not values or len(values) != 1 or not values[0]:
                    raise ValueError("missing query for resource")
                query = values[0]
            if resource != request_url(query, None, entry["base_url"]):
                raise ValueError("unexpected challenge resource")
            if amount != str(entry["amount"]):
                raise ValueError("unexpected amount")
            if recipient.lower() != entry["pay_to"].lower():
                raise ValueError("unexpected payTo")
        return Offer(dict(name=name, url=entry["base_url"], network=entry["network"],
                          asset=entry["asset"], payTo=entry["pay_to"],
                          offer_sha256=digest), int(amount))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RouteDead(f"ROUTE_DEAD: {exc}") from exc
