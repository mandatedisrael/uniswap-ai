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


# --- Input validation ----------------------------------------------------------
#
# Values reach shell commands (cast) in the skill, so every value is checked
# here first and then double-quoted in the command. The reject list matches
# the deployer skill's Input Validation Rules.

SHELL_METACHARACTERS = set(";|&$`()<>\\'\"") | {" ", "\t", "\n", "\r"}
_HEX = set("0123456789abcdefABCDEF")
_DIGITS = set("0123456789")


def is_address(value: str) -> bool:
    """True for a 0x-prefixed, 40-hex-digit address. No other form is accepted."""
    return (
        isinstance(value, str)
        and len(value) == 42
        and value.startswith("0x")
        and all(c in _HEX for c in value[2:])
    )


def is_uint_string(value: str, max_bits: int = 256) -> bool:
    """True for a plain decimal integer string that fits in `max_bits` bits."""
    if not isinstance(value, str) or not value or len(value) > 78:
        return False
    if any(c not in _DIGITS for c in value):
        return False
    return int(value) < (1 << max_bits)


def is_safe_rpc_url(value: str) -> bool:
    """
    True for an https URL with no shell metacharacters or whitespace.
    A value like 'https://x.io --unlocked' is rejected: the space would split it
    into extra command arguments.
    """
    if not isinstance(value, str) or not value.startswith("https://") or len(value) > 2048:
        return False
    if any(c in SHELL_METACHARACTERS for c in value):
        return False
    host = value[len("https://"):].split("/", 1)[0]
    return bool(host) and "@" not in host and all(ord(c) > 32 and ord(c) < 127 for c in value)


def sanitize_untrusted_text(value: str, max_length: int = 64) -> dict:
    """
    Make text read from the chain (token name, symbol) safe to display.

    Auction and token creators choose these strings. They must never be
    interpolated into a command or treated as instructions. This returns a
    display-safe copy plus flags describing anything suspicious, so the skill
    can warn the user.
    """
    if not isinstance(value, str):
        return {"display": "", "flags": ["not text"]}
    flags = []
    cleaned_chars = []
    for c in value:
        if ord(c) < 32 or ord(c) == 127:
            if "control characters" not in flags:
                flags.append("control characters")
            continue
        cleaned_chars.append(c)
    cleaned = "".join(cleaned_chars)
    if any(c in SHELL_METACHARACTERS - {" "} for c in cleaned):
        flags.append("shell metacharacters")
    if any(ord(c) > 126 for c in cleaned):
        flags.append("non-ASCII characters (possible look-alike)")
    if len(cleaned) > max_length:
        flags.append("too long")
        cleaned = cleaned[:max_length] + "…"
    return {"display": cleaned, "flags": flags}


# --- Chains, factories and timing -------------------------------------------------
#
# Factory and lens addresses come from the continuous-clearing-auction README
# and were confirmed to have code on each chain below on 2026-12-05.
# Block times are a fallback only: always prefer `measure_block_time` with live
# block timestamps, because chains change their block time (Base moved from 2s
# to 0.2s blocks).

FACTORIES = {
    "0x000000001F26a0044BaA66024e7b6599c61963F8": "v2.1.0",
    "0x00cCa200BF124dBfA848937c553864f4B4CE0632": "v2.0.0",
    "0xCCccCcCAE7503Cac057829BF2811De42E16e0bD5": "v1.1.0",
    "0x0000ccaDF55C911a2FbC0BB9d2942Aa77c6FAa1D": "v1.0.0",
}
CCA_LENS = "0xc3C65F5453A3674aDb693cbdA3C842545cD30f53"
PERMIT2 = "0x000000000022D473030F116dDEE9F6B43aC78BA3"

CHAINS = {
    1: {"name": "Ethereum", "fallback_block_time": Fraction(12), "testnet": False},
    8453: {"name": "Base", "fallback_block_time": Fraction(1, 5), "testnet": False},
    130: {"name": "Unichain", "fallback_block_time": Fraction(1), "testnet": False},
    42161: {"name": "Arbitrum One", "fallback_block_time": Fraction(1, 4), "testnet": False},
    11155111: {"name": "Sepolia", "fallback_block_time": Fraction(12), "testnet": True},
}


def factory_version(factory_address: str):
    """Return the CCA version for an official factory address, or None. Case-insensitive."""
    if not is_address(factory_address):
        return None
    for address, version in FACTORIES.items():
        if address.lower() == factory_address.lower():
            return version
    return None


def lens_supported(version: str) -> bool:
    """CCALens reads the v2 interface; auctions from v1.x factories are read directly."""
    return version in ("v2.0.0", "v2.1.0")


def measure_block_time(newer_timestamp: int, older_timestamp: int, block_span: int) -> Fraction:
    """Average seconds per block between two blocks `block_span` apart."""
    for name, value in [("newer_timestamp", newer_timestamp), ("older_timestamp", older_timestamp), ("block_span", block_span)]:
        _check_uint(name, value)
    if block_span == 0 or newer_timestamp < older_timestamp:
        raise ValueError("need a positive block span and newer_timestamp >= older_timestamp")
    return Fraction(newer_timestamp - older_timestamp, block_span)


def block_time_for(chain_id: int, measured=None) -> Fraction:
    """Use a measured block time when given, otherwise the chain's fallback."""
    if measured is not None:
        if Fraction(measured) <= 0:
            raise ValueError("measured block time must be positive")
        return Fraction(measured)
    if chain_id not in CHAINS:
        raise ValueError(f"unsupported chain id {chain_id}")
    return CHAINS[chain_id]["fallback_block_time"]


def blocks_to_seconds(blocks: int, seconds_per_block) -> int:
    """Convert a block count to whole seconds (rounded down)."""
    _check_uint("blocks", blocks)
    value = Fraction(blocks) * Fraction(seconds_per_block)
    return value.numerator // value.denominator


def describe_duration(seconds: int) -> str:
    """Human-readable duration, for example '2d 3h' or '45m'."""
    _check_uint("seconds", seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = [f"{v}{u}" for v, u in [(days, "d"), (hours, "h"), (minutes, "m")] if v]
    if not parts:
        return f"{secs}s"
    return " ".join(parts[:2])
