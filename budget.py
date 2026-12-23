"""Read-only ceilings and per-page allowance arithmetic in USDC micros."""
import hashlib
import json
from pathlib import Path

MAX_CAP = 150_000
MAX_PAGES = 50
MAX_WEEKLY = 3  # operator decision 2026-12-23 (was 2)


def load(path, pinned_sha256):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pinned_sha256:
        raise ValueError("budget file differs from pin")
    policy = json.loads(raw)
    for key, upper in (("cap", MAX_CAP), ("weekly_limit", MAX_WEEKLY)):
        if type(policy[key]) is not int or not 1 <= policy[key] <= upper:
            raise ValueError(f"invalid budget {key}")
    return policy


def page_limit(plan, seq, spent, price):
    if not 1 <= seq <= plan["planned_pages"]:
        raise ValueError("ROUTE_DEAD: page outside plan")
    limit = min(plan["offer_amount"], plan["cap"] - spent)
    if type(price) is not int or not 0 < price <= limit:
        raise ValueError("ROUTE_DEAD: page price above allowance or invalid")
    return limit
