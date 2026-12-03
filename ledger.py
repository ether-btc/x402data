"""Durable, append-only fetch and payment records."""
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        sync_directory(path.parent)
        yield stream


def rows(stream):
    stream.seek(0)
    return [json.loads(line) for line in stream]


def append(stream, **row):
    stream.write(json.dumps(row, sort_keys=True).encode() + b"\n")
    stream.flush()
    os.fsync(stream.fileno())
    return row


def spent(entries):
    amounts = {}
    completed = set()
    for row in entries:
        state = row["state"]
        if state == "started":
            continue
        key = (row["plan_id"], row["seq"])
        if state == "intent":
            if key in amounts:
                raise ValueError("duplicate payment intent")
            reserved = row["reserved"]
            if type(reserved) is not int or reserved < 0:
                raise ValueError("invalid ledger amount")
            amounts[key] = reserved
        elif state in ("settled", "failed"):
            if key not in amounts or key in completed:
                raise ValueError("unexpected payment outcome")
            completed.add(key)
            charge = row.get("charge_usdc_micros", row.get("amount"))
            if type(charge) is not int or charge < 0:
                raise ValueError("invalid ledger amount")
            amounts[key] = (max(amounts[key], charge)
                            if state == "failed" else charge)
        else:
            raise ValueError("unknown ledger state")
    return sum(amounts.values())
