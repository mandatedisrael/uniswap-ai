#!/usr/bin/env python3
"""Tests for errors.py: revert decoding and explanations."""

from errors import ERRORS, explain_revert


def word(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def abi_bytes(payload: bytes) -> str:
    padded = payload + b"\0" * (-len(payload) % 32)
    return word(32) + word(len(payload)) + padded.hex()


def error_string(text: str) -> str:
    return "0x08c379a0" + abi_bytes(text.encode())


def expect_error(exc_type, fn, *args):
    try:
        fn(*args)
    except exc_type:
        return
    raise AssertionError(f"{fn.__name__}{args!r} did not raise {exc_type.__name__}")


def test_table_is_well_formed():
    for selector, (signature, meaning, action) in ERRORS.items():
        assert selector.startswith("0x") and len(selector) == 10 and selector == selector.lower()
        assert "(" in signature and signature.endswith(")")
        assert meaning and action


def test_simple_bid_error():
    result = explain_revert("0x5f259e52")
    assert result["error"] == "BidMustBeAboveClearingPrice()"
    assert "clearing price" in result["meaning"]


def test_error_with_uint_args():
    result = explain_revert("0xae9d6dc2" + word(500) + word(400))
    assert result["error"] == "InvalidBidPriceTooHigh(uint256,uint256)"
    assert result["args"] == ["500", "400"]


def test_error_with_address_args():
    owner, other = "0x" + "aa" * 20, "0x" + "bb" * 20
    result = explain_revert("0x1515875c" + "00" * 12 + owner[2:] + "00" * 12 + other[2:])
    assert result["args"] == [owner, other]


def test_real_lens_revert_before_start():
    # Returned by CCALens.state() for a mainnet v2.1.0 auction that had not started (2026-12-05).
    result = explain_revert("0xd027b090")
    assert result["error"] == "CheckpointFailed()"
    assert "AuctionCreated" in result["action"]


def test_error_string_is_untrusted_and_sanitized():
    result = explain_revert(error_string("ok; rm -rf ~ $(curl x)"))
    assert result["error"] == "Error(string)" and result["untrusted"] is True
    display = result["args"][0]
    assert "shell metacharacters" in display["flags"]


def test_hook_failure_unwraps_inner_reason():
    inner = bytes.fromhex(error_string("not on allowlist")[2:])
    result = explain_revert("0x5d73cdc5" + abi_bytes(inner))
    assert result["error"] == "ValidationHookCallFailed(bytes)" and result["untrusted"] is True
    assert "bypass" in result["action"]
    assert result["inner"]["error"] == "Error(string)"
    assert result["inner"]["args"][0]["display"] == "not on allowlist"


def test_nested_hook_reverts_stop_recursing():
    payload = bytes.fromhex("5f259e52")
    for _ in range(5):
        payload = bytes.fromhex("5d73cdc5" + abi_bytes(payload))
    result = explain_revert("0x" + payload.hex())
    depth = 0
    while "inner" in result:
        result = result["inner"]
        depth += 1
    assert depth <= 2


def test_panic_code():
    result = explain_revert("0x4e487b71" + word(0x11))
    assert result["args"] == ["arithmetic overflow or underflow"]


def test_empty_and_unknown():
    assert explain_revert("0x")["selector"] is None
    unknown = explain_revert("0xdeadbeef")
    assert unknown["error"] == "unknown" and unknown["selector"] == "0xdeadbeef"


def test_truncated_args_do_not_crash():
    assert explain_revert("0xae9d6dc2" + word(5)[:10])["args"] == []
    assert explain_revert("0x08c379a0" + word(32))["args"][0]["display"] == ""


def test_rejects_bad_input():
    for bad in [None, 123, "5f259e52", "0x5f2", "0xzz259e52", "0x5f259e52; id"]:
        expect_error(ValueError, explain_revert, bad)


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} revert-explanation tests passed")


if __name__ == "__main__":
    main()
