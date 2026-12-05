#!/usr/bin/env python3
"""Tests for rescue.py: one ordered set of exits and claims for a wallet's bids."""

from rescue import plan_rescue
from test_exits import P, auction, chain

AUCTION = "0x" + "ab" * 20
OWNER = "0x1111111111111111111111111111111111111111"

# cast calldata 'claimTokensBatch(address,uint256[])' 0x1111111111111111111111111111111111111111 "[3,5]"
CAST_BATCH_3_5 = (
    "0xb8f163d6"
    "0000000000000000000000001111111111111111111111111111111111111111"
    "0000000000000000000000000000000000000000000000000000000000000040"
    "0000000000000000000000000000000000000000000000000000000000000002"
    "0000000000000000000000000000000000000000000000000000000000000003"
    "0000000000000000000000000000000000000000000000000000000000000005"
)
# cast calldata 'claimTokens(uint256)' 3
CAST_CLAIM_3 = "0x46e04a2f0000000000000000000000000000000000000000000000000000000000000003"


def bid(bid_id, start=100, max_price=P, exited=0, filled=0, owner=OWNER):
    return {"bid_id": bid_id, "owner": owner, "start_block": start, "exited_block": exited,
            "max_price": max_price, "tokens_filled": filled}


def expect_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


CPS = chain((100, 10), (600, 500), (1000, 900))


def test_exits_then_one_batch_claim():
    out = plan_rescue(AUCTION, OWNER, auction(1200, 1000), CPS, [bid(5), bid(3)])
    assert out["status"] == "ready"
    sigs = [s["signature"] for s in out["steps"]]
    assert sigs == ["exitBid(uint256)", "exitBid(uint256)", "claimTokensBatch(address,uint256[])"]
    assert [s["args"] for s in out["steps"][:2]] == [[3], [5]]  # ordered by bid id
    assert out["steps"][2]["data"] == CAST_BATCH_3_5
    assert "after the exits" in out["steps"][2]["description"]


def test_single_claim_uses_claim_tokens():
    out = plan_rescue(AUCTION, OWNER, auction(1200, 1000), CPS, [bid(3, exited=1001, filled=9)])
    assert [s["data"] for s in out["steps"]] == [CAST_CLAIM_3]
    assert "after the exits" not in out["steps"][0]["description"]
    # Exited bids need no checkpoints at all.
    assert plan_rescue(AUCTION, OWNER, auction(1200, 1000), {}, [bid(3, exited=1001, filled=9)])["steps"] == out["steps"]


def test_already_claimed_bids_are_done():
    out = plan_rescue(AUCTION, OWNER, auction(1200, 1000), CPS, [bid(3, exited=1001, filled=0)])
    assert out["status"] == "done" and out["steps"] == []


def test_not_graduated_refunds_without_claim():
    out = plan_rescue(AUCTION, OWNER, auction(1200, 1000, graduated=False), CPS, [bid(3), bid(5)])
    assert [s["signature"] for s in out["steps"]] == ["exitBid(uint256)"] * 2


def test_before_claim_block_exits_now_and_notes_claim():
    out = plan_rescue(AUCTION, OWNER, auction(1050, 1000), CPS, [bid(3)])
    assert out["status"] == "ready" and [s["signature"] for s in out["steps"]] == ["exitBid(uint256)"]
    assert "1100" in out["note"]


def test_stale_end_asks_for_checkpoint_once():
    cps = chain((100, 10), (600, 500))
    out = plan_rescue(AUCTION, OWNER, auction(1200, 600, graduated=False), cps, [bid(3), bid(5)])
    assert out["status"] == "checkpoint_first"
    assert [s["signature"] for s in out["steps"]] == ["checkpoint()"]


def test_live_auction_waits():
    out = plan_rescue(AUCTION, OWNER, auction(500, 300), chain((100, 10), (300, 20)), [bid(3)])
    assert out["status"] == "wait" and out["steps"] == [] and out["summary"] == {"wait": 1}


def test_mixed_bids():
    # One fully filled, one cleared at the max price, one already exited with tokens.
    cps = chain((100, 10), (600, 500), (1000, P))
    bids = [bid(1, max_price=2 * P), bid(2), bid(3, exited=900, filled=4)]
    out = plan_rescue(AUCTION, OWNER, auction(1200, 1000), cps, bids)
    assert [s["signature"] for s in out["steps"]] == [
        "exitBid(uint256)", "exitPartiallyFilledBid(uint256,uint64,uint64)", "claimTokensBatch(address,uint256[])"]
    assert out["steps"][1]["args"] == [2, 600, 0]
    assert out["steps"][2]["args"] == [OWNER, [1, 2, 3]]
    assert out["summary"] == {"exit": 1, "exit_partial": 1, "claim": 1}


def test_rejects_foreign_or_duplicate_bids():
    other = "0x" + "22" * 20
    expect_error(plan_rescue, AUCTION, OWNER, auction(1200, 1000), CPS, [bid(3, owner=other)])
    expect_error(plan_rescue, AUCTION, OWNER, auction(1200, 1000), CPS, [bid(3), bid(3)])
    expect_error(plan_rescue, AUCTION, OWNER, auction(1200, 1000), CPS, [])
    expect_error(plan_rescue, "0x12", OWNER, auction(1200, 1000), CPS, [bid(3)])
    # Owner comparison ignores checksum case.
    assert plan_rescue(AUCTION, OWNER.upper().replace("0X", "0x"), auction(1200, 1000), CPS, [bid(3)])["status"] == "ready"


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} rescue-planning tests passed")


if __name__ == "__main__":
    main()
