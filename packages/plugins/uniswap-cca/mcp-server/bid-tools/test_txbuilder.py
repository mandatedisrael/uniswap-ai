#!/usr/bin/env python3
"""Tests for txbuilder.py: calldata encoding and bid/exit/claim transactions."""

from exits import plan_exit
from logic import PERMIT2
from test_exits import auction, bid, chain
from txbuilder import MAX_TICK_PTR, build_bid, build_claim_batch, build_from_plan, encode_call, prev_tick_hint

OWNER = "0x068aA36C821E0b6AF45243477bB36698BBd60B99"
AUCTION = "0x8d155af2de509f0e7d85605da73fd6961ef880f4"
USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
NATIVE = "0x" + "0" * 40
FLOOR = 792281625142643375935439


def expect_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


# --- Encoding, checked against `cast calldata` -------------------------------------

def test_encode_matches_cast_submit_bid():
    expected = (
        "0xa52c8728"
        "000000000000000000000000000000000000000000014f8b588e368f08461f9e"
        "0000000000000000000000000000000000000000000000000008d8a44d7da000"
        "000000000000000000000000068aa36c821e0b6af45243477bb36698bbd60b99"
        "00000000000000000000000000000000000000000000a7c5ac471b4784230fcf"
        "00000000000000000000000000000000000000000000000000000000000000a0"
        "0000000000000000000000000000000000000000000000000000000000000000"
    )
    data = encode_call("submitBid(uint256,uint128,address,uint256,bytes)",
                       [1584563250285286751870878, 2490000000000000, OWNER, FLOOR, "0x"])
    assert data == expected


def test_encode_matches_cast_bytes_padding():
    expected = (
        "0xa52c8728"
        "0000000000000000000000000000000000000000000000000000000000000005"
        "0000000000000000000000000000000000000000000000000000000000000006"
        "000000000000000000000000068aa36c821e0b6af45243477bb36698bbd60b99"
        "0000000000000000000000000000000000000000000000000000000000000004"
        "00000000000000000000000000000000000000000000000000000000000000a0"
        "0000000000000000000000000000000000000000000000000000000000000006"
        "deadbeefcafe0000000000000000000000000000000000000000000000000000"
    )
    assert encode_call("submitBid(uint256,uint128,address,uint256,bytes)", [5, 6, OWNER, 4, "0xdeadbeefcafe"]) == expected


def test_encode_matches_cast_uint_array():
    expected = (
        "0xb8f163d6"
        "000000000000000000000000068aa36c821e0b6af45243477bb36698bbd60b99"
        "0000000000000000000000000000000000000000000000000000000000000040"
        "0000000000000000000000000000000000000000000000000000000000000002"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000001"
    )
    assert encode_call("claimTokensBatch(address,uint256[])", [OWNER, [0, 1]]) == expected


def test_encode_rejects_bad_values():
    expect_error(encode_call, "transfer(address,uint256)", [OWNER, 1])
    expect_error(encode_call, "exitBid(uint256)", [])
    expect_error(encode_call, "exitBid(uint256)", [-1])
    expect_error(encode_call, "exitPartiallyFilledBid(uint256,uint64,uint64)", [0, 1 << 64, 0])
    expect_error(encode_call, "submitBid(uint256,uint128,address,uint256,bytes)", [1, 1, "0x12", 1, "0x"])
    expect_error(encode_call, "submitBid(uint256,uint128,address,uint256,bytes)", [1, 1, OWNER, 1, "0xabc"])
    assert encode_call("checkpoint()", []) == "0xc2c4c5c1"


# --- Tick hint ------------------------------------------------------------------------

def test_prev_tick_hint():
    assert prev_tick_hint(1000, 100, 500) == 500  # next active tick below the bid
    assert prev_tick_hint(1000, 100, 1000) == 100  # equal: tick exists, hint unused
    assert prev_tick_hint(1000, 100, 2000) == 100  # above the bid
    assert prev_tick_hint(1000, 100, MAX_TICK_PTR) == 100  # no active tick


# --- Bids -------------------------------------------------------------------------------

def bid_params(**overrides):
    params = {
        "auction": AUCTION, "currency": USDC, "sender": OWNER, "owner": OWNER, "amount": 2_000_000_000,
        "max_price_q96": 2 * FLOOR, "floor_price_q96": FLOOR, "next_active_tick_price_q96": MAX_TICK_PTR,
        "erc20_allowance_to_permit2": 0, "permit2_amount": 0, "permit2_expiration": 0,
        "current_timestamp": 1_800_000_000, "currency_decimals": 6, "sender_balance": 10**30,
    }
    params.update(overrides)
    return params


def test_native_bid_sends_value():
    result = build_bid(bid_params(currency=NATIVE, amount=10**18))
    assert len(result["steps"]) == 1
    step = result["steps"][0]
    assert step["to"] == AUCTION and step["value"] == 10**18 and step["data"].startswith("0xa52c8728")
    assert len(result["warnings"]) == 1 and "gas" in result["warnings"][0]


def test_erc20_bid_needs_both_approvals():
    steps = build_bid(bid_params())["steps"]
    assert [s["signature"] for s in steps] == [
        "approve(address,uint256)", "approve(address,address,uint160,uint48)",
        "submitBid(uint256,uint128,address,uint256,bytes)"]
    assert steps[0]["to"] == USDC and steps[0]["args"] == [PERMIT2, 2_000_000_000]
    assert steps[1]["to"] == PERMIT2 and steps[1]["args"] == [USDC, AUCTION, 2_000_000_000, 1_800_003_600]
    assert all(s["value"] == 0 for s in steps)


def test_erc20_resets_nonzero_allowance_first():
    steps = build_bid(bid_params(erc20_allowance_to_permit2=5))["steps"]
    assert steps[0]["args"] == [PERMIT2, 0] and steps[1]["args"] == [PERMIT2, 2_000_000_000]


def test_erc20_skips_approvals_already_in_place():
    params = bid_params(erc20_allowance_to_permit2=2_000_000_000, permit2_amount=2_000_000_000,
                        permit2_expiration=1_800_000_600)
    assert [s["signature"] for s in build_bid(params)["steps"]] == ["submitBid(uint256,uint128,address,uint256,bytes)"]
    # An approval with under 10 minutes left could expire before the bid is mined: renew it.
    for expiration in [1_800_000_000, 1_800_000_599]:
        assert len(build_bid(dict(params, permit2_expiration=expiration))["steps"]) == 2


def test_bid_returns_the_human_amount():
    assert build_bid(bid_params())["amount"] == "2000"
    assert build_bid(bid_params(currency=NATIVE, amount=15 * 10**17, currency_decimals=18))["amount"] == "1.5"
    assert build_bid(bid_params(amount=1, currency_decimals=6))["amount"] == "0.000001"


def test_native_bid_checks_the_balance():
    expect_error(build_bid, bid_params(currency=NATIVE, amount=10**18, currency_decimals=18, sender_balance=10**17))


def test_owner_different_from_sender_warns():
    result = build_bid(bid_params(owner="0x" + "ab" * 20))
    assert len(result["warnings"]) == 1 and "owner" in result["warnings"][0]


def test_bid_rejects_bad_inputs():
    expect_error(build_bid, bid_params(amount=0))
    expect_error(build_bid, bid_params(amount=1 << 128))
    expect_error(build_bid, bid_params(amount=1 << 160 | 1, currency=USDC))
    expect_error(build_bid, bid_params(owner=NATIVE))
    expect_error(build_bid, bid_params(sender="0x12"))
    expect_error(build_bid, bid_params(sender_balance=1))
    expect_error(build_bid, bid_params(hook_data="0x1"))
    expect_error(build_bid, bid_params(currency_decimals=None))
    expect_error(build_bid, bid_params(currency_decimals=37))
    expect_error(build_bid, bid_params(sender_balance=None))


# --- Exits and claims ------------------------------------------------------------------

def test_build_from_plan():
    cps = chain((100, 10), (600, 500), (900, 1200), (1000, 1300))
    plan = plan_exit(4, bid(), auction(1200, 1000), cps)
    step = build_from_plan(AUCTION, plan)
    assert step["data"] == encode_call("exitPartiallyFilledBid(uint256,uint64,uint64)", [4, 600, 900])
    waiting = plan_exit(4, bid(), auction(500, 600), chain((100, 10), (600, 500)))
    assert build_from_plan(AUCTION, waiting) is None


def test_claim_batch():
    step = build_claim_batch(AUCTION, OWNER, [0, 1])
    assert step["signature"] == "claimTokensBatch(address,uint256[])"
    expect_error(build_claim_batch, AUCTION, OWNER, [])
    expect_error(build_claim_batch, AUCTION, OWNER, [1, 1])


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} transaction-builder tests passed")


if __name__ == "__main__":
    main()
