"""
Pure calculation helpers for bidding in a Continuous Clearing Auction (CCA).

Everything in this module is deterministic and offline: no network access,
no keys, no shell. The bidder skill calls these helpers so that the model
never does fixed-point arithmetic itself.

All prices in a CCA are Q96 fixed-point numbers: the number of raw currency
units paid per raw token unit, multiplied by 2**96.
"""

from fractions import Fraction

# Q96 fixed-point base (2**96). A Q96 value equal to this represents a 1:1 raw ratio.
Q96 = 1 << 96

# Largest decimals value we accept for a token or currency. ERC-20 decimals is a
# uint8, but real tokens never exceed 36 and larger values only signal bad data.
MAX_DECIMALS = 36


def _check_decimals(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < 0 or value > MAX_DECIMALS:
        raise ValueError(f"{name} must be between 0 and {MAX_DECIMALS}, got {value}")


def _parse_price(price: str) -> Fraction:
    """Parse a human price given as a decimal string, never as a float."""
    if isinstance(price, bool) or not isinstance(price, (str, int)):
        raise TypeError("price must be a decimal string such as '0.015' (floats lose precision)")
    text = str(price).strip()
    if not text or any(c not in "0123456789." for c in text) or text.count(".") > 1 or text == ".":
        raise ValueError(f"price must be a plain non-negative decimal string, got {price!r}")
    value = Fraction(text)
    if value <= 0:
        raise ValueError("price must be greater than zero")
    return value


def price_to_q96(price: str, token_decimals: int, currency_decimals: int) -> int:
    """
    Convert a human price (currency per one whole token) to a Q96 price.

    priceQ96 = floor(price * 10**currency_decimals * 2**96 / 10**token_decimals)

    Rounds down, so the result never exceeds the price the user stated.
    Example: 0.01 USDC (6 decimals) per 18-decimal token -> 0.01 * 2**96 / 10**12.
    """
    _check_decimals("token_decimals", token_decimals)
    _check_decimals("currency_decimals", currency_decimals)
    value = _parse_price(price) * (10 ** currency_decimals) * Q96 / (10 ** token_decimals)
    return value.numerator // value.denominator


def q96_to_price(price_q96: int, token_decimals: int, currency_decimals: int) -> Fraction:
    """Convert a Q96 price back to an exact human price (currency per whole token)."""
    _check_decimals("token_decimals", token_decimals)
    _check_decimals("currency_decimals", currency_decimals)
    if isinstance(price_q96, bool) or not isinstance(price_q96, int) or price_q96 < 0:
        raise ValueError("price_q96 must be a non-negative integer")
    return Fraction(price_q96 * (10 ** token_decimals), Q96 * (10 ** currency_decimals))


def format_decimal(value: Fraction, significant: int = 8) -> str:
    """
    Render a Fraction as a plain decimal string with a bounded number of
    significant digits, rounding toward zero. Never uses scientific notation.
    """
    if value < 0:
        raise ValueError("value must be non-negative")
    if value == 0:
        return "0"
    integer_part = value.numerator // value.denominator
    remainder = value - integer_part
    if integer_part > 0:
        int_digits = len(str(integer_part))
        places = max(significant - int_digits, 0)
    else:
        # Count leading zeros after the decimal point, then keep `significant` digits.
        leading = 0
        probe = remainder
        while probe * 10 < 1:
            probe *= 10
            leading += 1
        places = leading + significant
    scaled = value * (10 ** places)
    digits = scaled.numerator // scaled.denominator
    if places == 0:
        return str(digits)
    text = str(digits).rjust(places + 1, "0")
    whole, frac = text[:-places], text[-places:].rstrip("0")
    return f"{whole}.{frac}" if frac else whole
