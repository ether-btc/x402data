"""Payment transport interface. Live response and balance integration belongs to P2."""
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class Payment:
    body: bytes
    status: int
    balance_before: int
    balance_after: int

    @property
    def amount(self):
        return self.balance_before - self.balance_after


def bankr_call(url, limit, *, read_balance, decode_response, run=subprocess.run):
    """Call once and reconcile via injected Base USDC and raw response readers.

    Callers must reserve the payment before invoking this wrapper. Exceptions
    leave the amount unknown, so the ledger retains the reservation.
    """
    before = read_balance()
    dollars = f"{limit // 1_000_000}.{limit % 1_000_000:06d}"
    result = run(["bankr", "x402", "call", url, "--max-payment", dollars],
                 capture_output=True, check=False)
    after = read_balance()
    status, body = decode_response(result)
    return Payment(body, status, before, after)
