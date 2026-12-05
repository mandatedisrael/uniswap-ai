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

# Contract constants, from ConstantsLib.sol and MaxBidPriceLib.sol in
# Uniswap/continuous-clearing-auction v2.1.0.
MIN_FLOOR_PRICE = (1 << 32) + 1
MIN_TICK_SPACING = 2
MPS = 10_000_000  # milli-basis points: the whole supply
MAX_TOTAL_SUPPLY = 1 << 100
MAX_V4_PRICE = (1 << 160) - 1
LOWER_TOTAL_SUPPLY_THRESHOLD = 1 << 62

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


def _check_uint(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    if value >= 1 << 256:
        raise ValueError(f"{name} does not fit in a uint256")


# --- Bid price rules ---------------------------------------------------------


def max_bid_price(total_supply: int) -> int:
    """
    Port of MaxBidPriceLib.maxBidPrice: the highest Q96 price a bid may carry,
    given the auction's total token supply (raw units).
    """
    _check_uint("total_supply", total_supply)
    if total_supply == 0 or total_supply > MAX_TOTAL_SUPPLY:
        raise ValueError(f"total_supply must be between 1 and 2**100, got {total_supply}")
    if total_supply <= LOWER_TOTAL_SUPPLY_THRESHOLD:
        return MAX_V4_PRICE
    keeping_liquidity_under_max = ((1 << 154) // total_supply) ** 2
    keeping_currency_under_int128 = (1 << 222) // total_supply
    return min(keeping_liquidity_under_max, keeping_currency_under_int128)


def align_to_tick(price_q96: int, tick_spacing_q96: int, direction: str = "down") -> int:
    """
    Snap a Q96 price to a tick boundary. The contract rejects any tick price
    that is not an exact multiple of the tick spacing (TickPriceNotAtBoundary).
    """
    _check_uint("price_q96", price_q96)
    _check_uint("tick_spacing_q96", tick_spacing_q96)
    if tick_spacing_q96 < MIN_TICK_SPACING:
        raise ValueError(f"tick_spacing_q96 must be at least {MIN_TICK_SPACING}")
    if direction == "down":
        return price_q96 - price_q96 % tick_spacing_q96
    if direction == "up":
        return -(-price_q96 // tick_spacing_q96) * tick_spacing_q96
    raise ValueError("direction must be 'down' or 'up'")


def lowest_valid_bid_price(clearing_price_q96: int, tick_spacing_q96: int) -> int:
    """The smallest tick price strictly above the current clearing price."""
    _check_uint("clearing_price_q96", clearing_price_q96)
    return align_to_tick(clearing_price_q96 + 1, tick_spacing_q96, "up")


def check_bid_price(
    max_price_q96: int,
    clearing_price_q96: int,
    tick_spacing_q96: int,
    max_bid_price_q96: int,
) -> list[dict[str, str]]:
    """
    Check a bid's max price against the contract's rules before building a
    transaction. Returns a list of problems; an empty list means the price is valid.
    Each problem names the contract error it would trigger.
    """
    for name, value in [
        ("max_price_q96", max_price_q96),
        ("clearing_price_q96", clearing_price_q96),
        ("tick_spacing_q96", tick_spacing_q96),
        ("max_bid_price_q96", max_bid_price_q96),
    ]:
        _check_uint(name, value)
    problems = []
    if tick_spacing_q96 < MIN_TICK_SPACING or max_price_q96 % tick_spacing_q96 != 0:
        problems.append({
            "error": "TickPriceNotAtBoundary",
            "detail": "max price is not a multiple of the tick spacing",
        })
    if max_price_q96 <= clearing_price_q96:
        problems.append({
            "error": "BidMustBeAboveClearingPrice",
            "detail": "max price must be strictly above the current clearing price",
        })
    if max_price_q96 > max_bid_price_q96:
        problems.append({
            "error": "InvalidBidPriceTooHigh",
            "detail": "max price is above the auction's maximum bid price",
        })
    return problems


# --- Supply schedule -------------------------------------------------------------

_STEP_BYTES = 8  # each step is a uint64: mps (24 bits) | blockDelta (40 bits)


def decode_steps(auction_steps_data: str) -> list[dict[str, int]]:
    """
    Decode the auction's packed supply schedule (as returned on-chain) into
    a list of {mps, blockDelta}. Mirrors StepLib.parse and the length checks
    in StepStorage's constructor.
    """
    if not isinstance(auction_steps_data, str):
        raise TypeError("auction_steps_data must be a 0x-prefixed hex string")
    text = auction_steps_data.strip()
    if not text.startswith("0x") or any(c not in "0123456789abcdefABCDEF" for c in text[2:]):
        raise ValueError("auction_steps_data must be a 0x-prefixed hex string")
    raw = bytes.fromhex(text[2:]) if len(text) % 2 == 0 else None
    if raw is None:
        raise ValueError("auction_steps_data has an odd number of hex digits")
    if len(raw) == 0 or len(raw) % _STEP_BYTES != 0:
        raise ValueError("auction_steps_data length must be a non-zero multiple of 8 bytes")
    steps = []
    for offset in range(0, len(raw), _STEP_BYTES):
        word = int.from_bytes(raw[offset:offset + _STEP_BYTES], "big")
        steps.append({"mps": word >> 40, "blockDelta": word & 0xFFFFFFFFFF})
    return steps


def analyze_schedule(steps: list[dict[str, int]], start_block: int, end_block: int) -> dict:
    """
    Check a decoded schedule against the contract's rules and describe it.

    Returns the per-step block ranges, the share of supply released in the
    final block, and a list of problems (an empty list means the schedule is
    one the contract would have accepted).
    """
    _check_uint("start_block", start_block)
    _check_uint("end_block", end_block)
    problems = []
    if start_block >= end_block:
        problems.append("start block is not before end block (InvalidEndBlock)")
    total_mps = 0
    block = start_block
    ranges = []
    for i, step in enumerate(steps):
        mps, delta = step.get("mps"), step.get("blockDelta")
        _check_uint(f"steps[{i}].mps", mps)
        _check_uint(f"steps[{i}].blockDelta", delta)
        if delta == 0:
            problems.append(f"step {i} has zero length (StepBlockDeltaCannotBeZero)")
        ranges.append({"mps": mps, "startBlock": block, "endBlock": block + delta})
        total_mps += mps * delta
        block += delta
    if total_mps != MPS:
        problems.append(f"schedule sells {total_mps} mps, not {MPS} (InvalidStepDataMps)")
    if block != end_block:
        problems.append(f"schedule ends at block {block}, not {end_block} (InvalidEndBlockGivenStepData)")
    final_block_share = Fraction(steps[-1]["mps"], MPS) if steps else Fraction(0)
    return {
        "steps": ranges,
        "total_mps": total_mps,
        "final_block_share": final_block_share,
        "problems": problems,
    }
