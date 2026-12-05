#!/usr/bin/env python3
"""Tests for scan.py. Calldata is pinned to `cast calldata`; the result is a real mainnet response."""

import json
import os

from scan import MAX_SCAN, MULTICALL3, build_bid_scan, decode_bid_scan

AUCTION = "0x8d155af2de509f0e7d85605da73fd6961ef880f4"
FIXTURE = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "bid_scan_ethereum_8d155af2.json")))

# cast calldata 'aggregate3((address,bool,bytes)[])' "[($AUCTION,true,$(cast calldata 'bids(uint256)' 7))]"
CAST_ONE = (
    "0x82ad56cb"
    "0000000000000000000000000000000000000000000000000000000000000020"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000020"
    "0000000000000000000000008d155af2de509f0e7d85605da73fd6961ef880f4"
    "0000000000000000000000000000000000000000000000000000000000000001"
    "0000000000000000000000000000000000000000000000000000000000000060"
    "0000000000000000000000000000000000000000000000000000000000000024"
    "4423c5f10000000000000000000000000000000000000000000000000000000000000007"
    "00000000000000000000000000000000000000000000000000000000"
)


def expect_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_single_read_matches_cast():
    scan = build_bid_scan(AUCTION, 7, 1)
    assert scan["data"] == CAST_ONE and scan["to"] == MULTICALL3 and scan["value"] == "0"


def test_three_reads_match_fixture_request():
    # The fixture's result came from this exact request (checked equal to cast's encoding).
    scan = build_bid_scan(FIXTURE["auction"], FIXTURE["first_bid_id"], FIXTURE["count"])
    assert scan["data"].startswith("0x82ad56cb") and len(scan["data"]) == 1482


def test_decode_real_result():
    out = decode_bid_scan(FIXTURE["result"], 0)
    assert out["read"] == 3 and out["missing"] == [2]
    first, second = out["bids"]
    assert first == {
        "bid_id": 0, "start_block": 24329647, "start_cumulative_mps": 516, "exited_block": 0,
        "max_price": 1584563250285286751870878, "owner": "0x068aa36c821e0b6af45243477bb36698bbd60b99",
        "amount_q96": 197278124660518200607924436336640000000000000, "tokens_filled": 0,
    }
    assert second["bid_id"] == 1 and second["owner"] == "0xe298932899e883372428bf9cc403d80061d66026"


def test_filter_by_owner_is_case_insensitive():
    out = decode_bid_scan(FIXTURE["result"], 0, "0x068aA36C821E0b6AF45243477bB36698BBd60B99")
    assert [b["bid_id"] for b in out["bids"]] == [0]
    assert decode_bid_scan(FIXTURE["result"], 0, "0x" + "11" * 20)["bids"] == []


def test_start_id_offsets_ids():
    out = decode_bid_scan(FIXTURE["result"], 40)
    assert [b["bid_id"] for b in out["bids"]] == [40, 41] and out["missing"] == [42]


def test_rejects_bad_input():
    expect_error(build_bid_scan, "0x1234", 0, 1)
    expect_error(build_bid_scan, AUCTION, 0, 0)
    expect_error(build_bid_scan, AUCTION, 0, MAX_SCAN + 1)
    expect_error(build_bid_scan, AUCTION, -1, 1)
    expect_error(build_bid_scan, AUCTION, True, 1)
    expect_error(decode_bid_scan, "0xzz", 0)
    expect_error(decode_bid_scan, "1234", 0)
    expect_error(decode_bid_scan, FIXTURE["result"][:200], 0)  # truncated
    expect_error(decode_bid_scan, FIXTURE["result"], 0, "not-an-address")


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} bid-scan tests passed")


if __name__ == "__main__":
    main()
