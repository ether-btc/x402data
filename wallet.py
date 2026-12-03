"""Read the Bankr Base USDC balance without modifying the wallet."""
import json
import subprocess
from decimal import Decimal, DecimalException, localcontext

from offers import USDC


def read_usdc_micros(*, run=subprocess.run, timeout=30):
    """Return an exact balance in micros, or fail closed if it is unavailable."""
    try:
        result = run(["bankr", "wallet", "portfolio", "--json"],
                     capture_output=True, check=False, timeout=timeout)
        if result.returncode != 0:
            raise ValueError("portfolio command failed")
        output = result.stdout.decode("utf-8") if isinstance(result.stdout, bytes) else result.stdout
        data, _ = json.JSONDecoder().raw_decode(output, output.index("{"))
        tokens = data["balances"]["base"]["tokenBalances"]
        token, = (entry for entry in tokens if entry["address"].lower() == USDC.lower())
        balance = token["token"]["balance"] if "token" in token else token["balance"]
        if not isinstance(balance, str):
            raise ValueError("invalid USDC balance")
        amount = Decimal(balance)
        if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -6:
            raise ValueError("invalid USDC balance")
        with localcontext() as context:
            context.prec = max(28, len(amount.as_tuple().digits) + 6)
            micros = amount * 1_000_000
        if micros != micros.to_integral_value():
            raise ValueError("invalid USDC balance")
        return int(micros)
    except (subprocess.TimeoutExpired, OSError, UnicodeError, KeyError, TypeError,
            AttributeError, DecimalException, ValueError) as exc:
        raise ValueError("unable to read Base USDC balance") from exc
