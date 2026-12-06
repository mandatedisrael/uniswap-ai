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


# keccak256("AuctionCreated(address,address,uint256,bytes)"), the same in every factory version.
AUCTION_CREATED_TOPIC = "0x7ede475fad18ccf0039f2b956c4d43a8b4ed0853de4daaa8ae25299f331ae3b9"

_PARAMETER_FIELDS = [
    # (name, kind, bits) in AuctionParameters order; identical in v1.0.0 to v2.1.0.
    ("currency", "address", 160),
    ("tokensRecipient", "address", 160),
    ("fundsRecipient", "address", 160),
    ("startBlock", "uint", 64),
    ("endBlock", "uint", 64),
    ("claimBlock", "uint", 64),
    ("tickSpacing", "uint", 256),
    ("validationHook", "address", 160),
    ("floorPrice", "uint", 256),
    ("requiredCurrencyRaised", "uint", 128),
]


def _hex_bytes(name: str, value: str) -> bytes:
    if not isinstance(value, str) or not value.startswith("0x") or len(value) % 2:
        raise ValueError(f"{name} must be an even-length 0x-prefixed hex string")
    if any(c not in _HEX for c in value[2:]):
        raise ValueError(f"{name} must be hex")
    return bytes.fromhex(value[2:])


def _word(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 32 > len(data):
        raise ValueError("ABI data is truncated")
    return int.from_bytes(data[offset:offset + 32], "big")


def _dynamic_bytes(data: bytes, offset: int) -> bytes:
    length = _word(data, offset)
    start = offset + 32
    if length > len(data) - start:
        raise ValueError("ABI bytes length runs past the end of the data")
    return data[start:start + length]


MAX_TOKEN_TEXT_HEX = 4096


def decode_token_text(raw: str) -> dict:
    """
    Decode a token's name() or symbol() from the raw eth_call result, then sanitize it.

    Reading the raw hex (cast call without a return type) keeps the creator's text
    out of the agent's context until it has been cleaned. Accepts an ABI string
    or a bytes32 (older tokens such as MKR return bytes32). Returns
    sanitize_untrusted_text's {display, flags} plus "encoding".
    """
    if isinstance(raw, str) and len(raw) > MAX_TOKEN_TEXT_HEX:
        return {"display": "", "flags": ["too long"], "encoding": "rejected"}
    data = _hex_bytes("raw", raw)
    if len(data) == 32:
        text, encoding = data.rstrip(b"\x00"), "bytes32"
    else:
        try:
            offset = _word(data, 0)
            if offset != 32:
                raise ValueError("unexpected offset")
            text, encoding = _dynamic_bytes(data, offset), "string"
        except ValueError:
            return {"display": "", "flags": ["not an ABI string"], "encoding": "unknown"}
    result = sanitize_untrusted_text(text.decode("utf-8", errors="replace"))
    if "�" in result["display"] and "invalid UTF-8" not in result["flags"]:
        result["flags"].append("invalid UTF-8")
    result["encoding"] = encoding
    return result


def _address_from_word(value: int, name: str) -> str:
    if value >> 160:
        raise ValueError(f"{name} is not a valid address word")
    return "0x" + value.to_bytes(20, "big").hex()


def decode_auction_created(emitter: str, topics: list, data: str) -> dict:
    """
    Decode and verify an AuctionCreated log from a CCA factory.

    This is the provenance proof and the configuration source in one: the
    factory emits abi.encode(AuctionParameters) after resolving recipients,
    and requiredCurrencyRaised has no public getter on the auction itself.

    Raises ValueError unless the log came from an official factory and is well formed.
    """
    version = factory_version(emitter)
    if version is None:
        raise ValueError("log was not emitted by an official CCA factory")
    if not isinstance(topics, list) or len(topics) != 3:
        raise ValueError("AuctionCreated has exactly three topics")
    if not isinstance(topics[0], str) or topics[0].lower() != AUCTION_CREATED_TOPIC:
        raise ValueError("log is not an AuctionCreated event")
    indexed = [_hex_bytes(f"topics[{i}]", t) for i, t in enumerate(topics[1:], start=1)]
    if any(len(t) != 32 for t in indexed):
        raise ValueError("topics must be 32 bytes")
    auction = _address_from_word(int.from_bytes(indexed[0], "big"), "auction")
    token = _address_from_word(int.from_bytes(indexed[1], "big"), "token")

    raw = _hex_bytes("data", data)
    amount = _word(raw, 0)
    if amount == 0 or amount >> 128:
        raise ValueError("amount is not a valid uint128 token supply")
    config = _dynamic_bytes(raw, _word(raw, 32))

    # configData = abi.encode(AuctionParameters): a tuple with a dynamic member,
    # so it starts with the offset of the tuple head.
    head = _word(config, 0)
    params = {}
    for i, (name, kind, bits) in enumerate(_PARAMETER_FIELDS):
        value = _word(config, head + 32 * i)
        if kind == "address":
            params[name] = _address_from_word(value, name)
        else:
            if value >> bits:
                raise ValueError(f"{name} does not fit in uint{bits}")
            params[name] = value
    steps_offset = _word(config, head + 32 * len(_PARAMETER_FIELDS))
    params["auctionStepsData"] = "0x" + _dynamic_bytes(config, head + steps_offset).hex()

    return {
        "factory_version": version,
        "auction": auction,
        "token": token,
        "total_supply": amount,
        "parameters": params,
    }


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


# --- Auction vetting -------------------------------------------------------------
#
# The CCA documentation ("Bidder responsibilities") says an auction can be
# configured with an excessive floor price, extreme start and end blocks, a
# malicious token, or an unrealistic graduation threshold, and that it is the
# bidder's job to check. These rules turn auction parameters into a report.

PASS, INFO, WARN, FAIL = "pass", "info", "warn", "fail"
_SEVERITY = {PASS: 0, INFO: 0, WARN: 1, FAIL: 2}

# Thresholds. The final-block share and minimum decimals match the deployer
# skill's validation rules; one basis point of tick spacing matches the CCA
# integration guidelines.
MIN_FINAL_BLOCK_SHARE = Fraction(1, 10)
RECOMMENDED_FINAL_BLOCK_SHARE = Fraction(3, 10)
MIN_TOKEN_DECIMALS = 6
MIN_TICK_SPACING_BPS = Fraction(1, 10_000)
LONG_CLAIM_DELAY_SECONDS = 7 * 86400
ZERO_ADDRESS = "0x" + "0" * 40


LIVE_VET_FIELDS = ("chain_id", "current_block", "token_decimals", "currency_decimals", "currency_raised",
                   "auction_token_balance", "seconds_per_block", "reference_price", "token_flags", "currency_flags")


def vet_auction_from_log(auction: str, log, live: dict) -> dict:
    """
    Vet an auction whose provenance and configuration come only from its AuctionCreated log.

    log is {"emitter", "topics", "data"} from the creation transaction's receipt, or
    None when no such log was found. The factory version and every configuration
    value are taken from the decoded log, so a caller cannot assert provenance or
    supply configuration of its own. live holds only values read from the chain now
    (LIVE_VET_FIELDS).
    """
    if not is_address(auction):
        raise ValueError("auction must be a 0x-prefixed 20-byte address")
    extra = set(live) - set(LIVE_VET_FIELDS)
    if extra:
        raise ValueError(f"these values must come from the AuctionCreated log, not the caller: {sorted(extra)}")
    if log is None:
        return {"verdict": FAIL, "facts": {},
                "checks": [{"id": "provenance", "status": FAIL,
                            "message": "No AuctionCreated log from an official CCA factory was found. Do not bid."}]}
    if not isinstance(log, dict):
        raise ValueError("log must be an object with emitter, topics and data")
    decoded = decode_auction_created(log.get("emitter"), log.get("topics"), log.get("data"))
    if decoded["auction"] != auction.lower():
        raise ValueError("this AuctionCreated log is for a different auction")
    p = decoded["parameters"]
    return vet_auction({
        **live,
        "factory_version": decoded["factory_version"],
        "start_block": p["startBlock"],
        "end_block": p["endBlock"],
        "claim_block": p["claimBlock"],
        "floor_price_q96": p["floorPrice"],
        "tick_spacing_q96": p["tickSpacing"],
        "required_currency_raised": p["requiredCurrencyRaised"],
        "auction_steps_data": p["auctionStepsData"],
        "validation_hook": p["validationHook"],
        "currency": p["currency"],
        "total_supply": decoded["total_supply"],
    })


def vet_auction(params: dict) -> dict:
    """
    Vet a CCA auction before bidding.

    `params` keys (integers unless stated):
      chain_id, factory_version (str or None: None means provenance not proven),
      current_block, start_block, end_block, claim_block,
      floor_price_q96, tick_spacing_q96, total_supply, required_currency_raised,
      token_decimals, currency_decimals, auction_steps_data (hex str),
      validation_hook (address str),
      currency (address str; the zero address means native ETH),
      optional: seconds_per_block (Fraction/int), currency_raised,
      auction_token_balance (the auction's balance of its own token),
      currency_flags (list of str: 'no_code'),
      reference_price (decimal str, currency per token, from a source the user trusts),
      token_flags (list of str: 'fee_on_transfer', 'no_code', 'unverified').

    Returns {"verdict", "checks": [{"id", "status", "message"}], "facts"}.
    The verdict is the worst status: 'fail' means do not bid.
    """
    checks = []

    def add(check_id, status, message):
        checks.append({"id": check_id, "status": status, "message": message})

    chain_id = params.get("chain_id")
    token_decimals = params.get("token_decimals")
    currency_decimals = params.get("currency_decimals")
    floor = params.get("floor_price_q96")
    spacing = params.get("tick_spacing_q96")
    supply = params.get("total_supply")
    required = params.get("required_currency_raised")
    current, start, end, claim = (params.get(k) for k in ("current_block", "start_block", "end_block", "claim_block"))
    for name in ["token_decimals", "currency_decimals", "floor_price_q96", "tick_spacing_q96", "total_supply",
                 "required_currency_raised", "current_block", "start_block", "end_block", "claim_block"]:
        _check_uint(name, params.get(name))
    _check_decimals("token_decimals", token_decimals)
    _check_decimals("currency_decimals", currency_decimals)
    seconds_per_block = block_time_for(chain_id, params.get("seconds_per_block"))
    facts = {"chain": CHAINS[chain_id]["name"], "seconds_per_block": format_decimal(Fraction(seconds_per_block), 4)}

    # 1. Provenance: only auctions created by an official factory.
    version = params.get("factory_version")
    if version not in FACTORIES.values():
        add("provenance", FAIL, "Not proven to be created by an official CCA factory. Do not bid.")
    else:
        add("provenance", PASS, f"Created by the official {version} factory.")
        facts["factory_version"] = version

    # 2. Token behaviour reported by the caller's on-chain checks.
    flags = set(params.get("token_flags") or [])
    if "no_code" in flags:
        add("token", FAIL, "The token address has no contract code.")
    if "fee_on_transfer" in flags:
        add("token", FAIL, "The token takes a fee on transfer, which the CCA does not support.")
    if "unverified" in flags:
        add("token_source", WARN, "The token's source code is not verified on a block explorer.")
    # A real case on Ethereum: an auction whose currency was set to Base's USDC
    # address, which has no code on Ethereum.
    currency = params.get("currency") or ZERO_ADDRESS
    currency_flags = set(params.get("currency_flags") or [])
    if not is_address(currency):
        add("currency", FAIL, "Currency address is malformed.")
    elif currency.lower() == ZERO_ADDRESS:
        add("currency", PASS, "Bids are paid in the chain's native currency.")
    elif "no_code" in currency_flags:
        add("currency", FAIL, f"The currency {currency} has no contract code on this chain; it may be an address from another chain. Do not bid.")
    else:
        add("currency", PASS, f"Bids are paid in the ERC-20 token {currency}, through Permit2.")
    if token_decimals < MIN_TOKEN_DECIMALS:
        add("token_decimals", WARN, f"The token has {token_decimals} decimals; the CCA documents limitations below {MIN_TOKEN_DECIMALS}.")

    # 3. Timing.
    if not (start < end <= claim):
        add("timing", FAIL, "Block range is invalid (needs start < end <= claim).")
    else:
        if current >= end:
            add("timing", FAIL, "The auction has ended; bids are no longer accepted.")
        elif current < start:
            wait = blocks_to_seconds(start - current, seconds_per_block)
            add("timing", INFO, f"Not started yet; starts in about {describe_duration(wait)}.")
        else:
            left = blocks_to_seconds(end - current, seconds_per_block)
            add("timing", PASS, f"Live; ends in about {describe_duration(left)}.")
        claim_delay = blocks_to_seconds(claim - end, seconds_per_block)
        if claim_delay > LONG_CLAIM_DELAY_SECONDS:
            add("claim_delay", WARN, f"Tokens cannot be claimed until about {describe_duration(claim_delay)} after the auction ends.")
        facts["claim_delay"] = describe_duration(claim_delay)

    # Funding: bids revert with TokensNotReceived until the auction holds its
    # whole supply and onTokensReceived() (permissionless) has been called.
    balance = params.get("auction_token_balance")
    if balance is not None:
        _check_uint("auction_token_balance", balance)
        if balance >= supply:
            add("funding", PASS, "The auction holds its full token supply.")
        elif current < start:
            add("funding", WARN, "The auction does not hold its token supply yet; bids will revert with TokensNotReceived until the creator funds it.")
        else:
            add("funding", FAIL, "The auction has started but does not hold its token supply; bids revert with TokensNotReceived.")

    # 4. Supply and price bounds.
    if supply == 0 or supply > MAX_TOTAL_SUPPLY:
        add("supply", FAIL, "Total supply is outside the contract's allowed range.")
        max_price = None
    else:
        max_price = max_bid_price(supply)
    if floor < MIN_FLOOR_PRICE or spacing < MIN_TICK_SPACING or floor % max(spacing, 1) != 0:
        add("price_params", FAIL, "Floor price or tick spacing breaks the contract's rules; the data is wrong or not a CCA.")
    else:
        floor_human = q96_to_price(floor, token_decimals, currency_decimals)
        facts["floor_price"] = format_decimal(floor_human)
        if Fraction(spacing, floor) < MIN_TICK_SPACING_BPS:
            add("tick_spacing", WARN, "Tick spacing is under 1 basis point of the floor price: bids cost more gas and the auction risks running out of gas to finish.")
        reference = params.get("reference_price")
        if reference is not None:
            ref = _parse_price(reference)
            if floor_human > ref:
                add("floor_price", WARN, f"Floor price {format_decimal(floor_human)} is above your reference price {format_decimal(ref)}.")
            else:
                add("floor_price", PASS, "Floor price is at or below your reference price.")
        else:
            add("floor_price", INFO, f"Floor price is {format_decimal(floor_human)} per token. Compare it with a price you trust.")
        if max_price is not None and floor + spacing > max_price:
            add("price_params", FAIL, "No valid bid price exists above the floor.")

    # 5. Graduation: no bid can be exited until the auction graduates.
    if supply and floor >= MIN_FLOOR_PRICE:
        raise_at_floor = supply * floor // Q96
        if required == 0:
            add("graduation", INFO, "No minimum raise: the auction graduates with any amount.")
        elif required > raise_at_floor:
            # Round up: a clearing price below this cannot graduate.
            needed_q96 = -(-required * Q96 // supply)
            needed = format_decimal(q96_to_price(needed_q96, token_decimals, currency_decimals))
            add("graduation", WARN, "Graduation needs more than selling the whole supply at the floor price; "
                f"it only graduates if the price clears at about {needed} or higher. "
                "If it does not graduate, bids are refunded but funds stay locked until the auction ends.")
        else:
            add("graduation", PASS, "Graduation is reachable at or near the floor price.")
        raised = params.get("currency_raised")
        if raised is not None and required:
            _check_uint("currency_raised", raised)
            facts["graduation_progress"] = format_decimal(Fraction(raised * 100, required), 4) + "%"

    # 6. Supply schedule.
    try:
        steps = decode_steps(params.get("auction_steps_data"))
        schedule = analyze_schedule(steps, start, end)
    except (TypeError, ValueError) as exc:
        add("schedule", FAIL, f"Supply schedule could not be decoded: {exc}")
    else:
        if schedule["problems"]:
            add("schedule", FAIL, "Supply schedule breaks contract rules: " + "; ".join(schedule["problems"]))
        share = schedule["final_block_share"]
        facts["final_block_share"] = format_decimal(share * 100, 4) + "%"
        if share < MIN_FINAL_BLOCK_SHARE:
            add("final_block", WARN, f"Only {facts['final_block_share']} of supply sells in the final block, so the final price is easier to manipulate.")
        elif share < RECOMMENDED_FINAL_BLOCK_SHARE:
            add("final_block", INFO, f"{facts['final_block_share']} of supply sells in the final block (about 30% is typical).")
        else:
            add("final_block", PASS, f"{facts['final_block_share']} of supply sells in the final block.")

    # 7. Validation hook: may reject the bidder or require hook data.
    hook = params.get("validation_hook") or ZERO_ADDRESS
    if not is_address(hook):
        add("validation_hook", FAIL, "Validation hook address is malformed.")
    elif hook.lower() != ZERO_ADDRESS:
        add("validation_hook", WARN, f"Bids are checked by validation hook {hook}. It may reject your bid or require extra data; never try to bypass it.")
    else:
        add("validation_hook", PASS, "No validation hook.")

    worst = max((_SEVERITY[c["status"]] for c in checks), default=0)
    verdict = {0: PASS, 1: WARN, 2: FAIL}[worst]
    return {"verdict": verdict, "checks": checks, "facts": facts}
