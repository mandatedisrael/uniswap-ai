#!/usr/bin/env python3
"""
Tests for the CCA bid-tools logic.

Run with: python3 test_logic.py
Imports logic.py only (not server.py), so no MCP dependency is needed.
"""

from fractions import Fraction

from logic import Q96, format_decimal, price_to_q96, q96_to_price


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


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} bid-tools tests passed")


if __name__ == "__main__":
    main()
