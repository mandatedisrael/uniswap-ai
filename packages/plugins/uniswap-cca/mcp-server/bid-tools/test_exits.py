#!/usr/bin/env python3
"""Tests for exits.py: exit and claim planning and checkpoint hints."""

from exits import MAX_BLOCK, plan_exit

P = 1000  # bid max price used in most tests


def chain(*points):
    """Build a checkpoint dict from (block, clearing_price) pairs in ascending order."""
    cps = {}
    blocks = [b for b, _ in points]
    for i, (block, price) in enumerate(points):
        cps[block] = {
            "clearing_price": price,
            "prev": blocks[i - 1] if i else 0,
            "next": blocks[i + 1] if i + 1 < len(blocks) else MAX_BLOCK,
        }
    return cps


def bid(start=100, max_price=P, exited=0, filled=0):
    return {"start_block": start, "exited_block": exited, "max_price": max_price, "tokens_filled": filled}


def auction(current, last, graduated=True, end=1000, claim=1100, **extra):
    return {"current_block": current, "end_block": end, "claim_block": claim,
            "last_checkpointed_block": last, "graduated": graduated, **extra}


def expect_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


# --- Live auction ---------------------------------------------------------------

def test_live_not_graduated_waits():
    plan = plan_exit(0, bid(), auction(500, 300, graduated=False), chain((100, 10), (300, 20)))
    assert plan["action"] == "wait" and "graduates" in plan["reason"]


def test_live_active_bid_waits():
    plan = plan_exit(0, bid(), auction(500, 300), chain((100, 10), (300, 20)))
    assert plan["action"] == "wait" and plan["call"] is None


def test_live_at_clearing_price_waits():
    plan = plan_exit(0, bid(), auction(500, 300), chain((100, 10), (300, P)))
    assert plan["action"] == "wait" and "partially filling" in plan["reason"]


def test_live_outbid_exits_with_hints():
    cps = chain((50, 5), (100, 10), (200, 400), (300, P), (400, 1500), (450, 2000))
    plan = plan_exit(7, bid(), auction(500, 450), cps)
    assert plan["action"] == "exit_partial"
    assert plan["call"] == "exitPartiallyFilledBid(uint256,uint64,uint64)"
    assert plan["args"] == [7, 200, 400]


def test_live_outbid_not_yet_checkpointed():
    cps = chain((100, 10), (300, 20))
    plan = plan_exit(0, bid(), auction(500, 300, live_clearing_price=P + 1), cps)
    assert plan["action"] == "checkpoint_first" and plan["call"] == "checkpoint()"
    assert plan_exit(0, bid(), auction(500, 300, live_clearing_price=P), cps)["action"] == "wait"


def test_outbid_right_after_start_uses_start_as_last_fully_filled():
    cps = chain((100, 10), (101, 2000))
    assert plan_exit(0, bid(), auction(500, 101), cps)["args"] == [0, 100, 101]


# --- Ended auction --------------------------------------------------------------

def test_ended_not_graduated_refunds():
    plan = plan_exit(3, bid(), auction(1000, 1000, graduated=False), chain((100, 10), (1000, 20)))
    assert plan["action"] == "exit" and plan["call"] == "exitBid(uint256)" and plan["args"] == [3]


def test_ended_fully_filled_uses_exit_bid():
    plan = plan_exit(0, bid(), auction(1200, 1000), chain((100, 10), (1000, 900)))
    assert plan["action"] == "exit" and plan["args"] == [0]


def test_ended_at_final_price_partial_with_zero_outbid():
    plan = plan_exit(0, bid(), auction(1200, 1000), chain((100, 10), (600, 500), (1000, P)))
    assert plan["action"] == "exit_partial" and plan["args"] == [0, 600, 0]


def test_ended_outbid_partial():
    cps = chain((100, 10), (600, 500), (800, P), (900, 1200), (1000, 1300))
    plan = plan_exit(0, bid(), auction(1200, 1000), cps)
    assert plan["args"] == [0, 600, 900]


def test_ended_without_end_checkpoint_asks_for_checkpoint():
    cps = chain((100, 10), (600, 500))
    plan = plan_exit(0, bid(), auction(1200, 600), cps)
    assert plan["action"] == "checkpoint_first" and plan["call"] == "checkpoint()"
    # A final price alone is not enough: graduation may change at the final checkpoint.
    assert plan_exit(0, bid(), auction(1200, 600, final_clearing_price=900), cps)["action"] == "checkpoint_first"


def test_stale_not_graduated_getter_is_not_trusted():
    # Mainnet case: isGraduated() was false until the end block was checkpointed,
    # then true. Planning a refund exitBid from the stale getter reverted with
    # CannotExitBid because the bid's max price was not above the final price.
    cps = chain((100, 10), (600, 500))
    stale = auction(1200, 600, graduated=False)
    assert plan_exit(0, bid(), stale, cps)["action"] == "checkpoint_first"
    known = auction(1200, 600, graduated=False, final_clearing_price=1100, final_graduated=True)
    assert plan_exit(0, bid(), known, cps)["args"] == [0, 600, 1000]


def test_ended_with_simulated_final_state():
    cps = chain((100, 10), (600, 500))

    def final(price, graduated=True):
        return auction(1200, 600, final_clearing_price=price, final_graduated=graduated)

    assert plan_exit(0, bid(), final(900), cps)["action"] == "exit"
    # Final price above the bid: the end block itself becomes the outbid checkpoint.
    assert plan_exit(0, bid(), final(1100), cps)["args"] == [0, 600, 1000]
    assert plan_exit(0, bid(), final(P), cps)["args"] == [0, 600, 0]
    refund = plan_exit(0, bid(), final(1100, graduated=False), cps)
    assert refund["action"] == "exit" and "without graduating" in refund["reason"]
    expect_error(plan_exit, 0, bid(), final(400), cps)
    expect_error(plan_exit, 0, bid(), auction(1200, 600, final_clearing_price=900, final_graduated="yes"), cps)


def test_only_checkpoints_from_bid_start_are_used():
    # Earlier checkpoints are ignored; the hint can never be before the bid's start.
    cps = chain((10, 1), (50, 5), (100, 10), (1000, 2000))
    assert plan_exit(0, bid(), auction(1200, 1000), cps)["args"] == [0, 100, 1000]


# --- Claims ----------------------------------------------------------------------

def test_claim_flow():
    cps = chain((100, 10), (1000, 900))
    exited = bid(exited=1001, filled=55)
    assert plan_exit(0, exited, auction(1050, 1000), cps)["action"] == "wait"
    plan = plan_exit(0, exited, auction(1100, 1000), cps)
    assert plan["action"] == "claim" and plan["call"] == "claimTokens(uint256)" and plan["args"] == [0]
    assert plan_exit(0, bid(exited=1001, filled=0), auction(1100, 1000), cps)["action"] == "done"
    assert plan_exit(0, exited, auction(1100, 1000, graduated=False), cps)["action"] == "done"


# --- Bad data --------------------------------------------------------------------

def test_walk_stops_at_first_checkpoint_below_max():
    # Only checkpoints back to the first one priced below the bid are needed.
    full = chain((100, 10), (200, 300), (600, 500), (800, P), (900, 1200), (1000, 1300))
    short = {b: full[b] for b in (600, 800, 900, 1000)}
    assert plan_exit(0, bid(), auction(1200, 1000), full) == plan_exit(0, bid(), auction(1200, 1000), short)
    assert plan_exit(0, bid(), auction(1200, 1000), short)["args"] == [0, 600, 900]
    # A fully filled bid needs only the last checkpoint.
    assert plan_exit(0, bid(max_price=2000), auction(1200, 1000), {1000: full[1000]})["action"] == "exit"


def test_rejects_inconsistent_or_missing_checkpoints():
    # max_price 25 or 15 forces the walk through the broken part of each chain.
    good = chain((100, 10), (300, 20), (500, 30))
    missing = dict(good)
    del missing[300]
    expect_error(plan_exit, 0, bid(max_price=25), auction(600, 500), missing)
    decreasing = chain((100, 10), (300, 50), (500, 30))
    expect_error(plan_exit, 0, bid(max_price=25), auction(600, 500), decreasing)
    broken = chain((100, 10), (300, 20), (500, 30))
    broken[300]["next"] = 400
    expect_error(plan_exit, 0, bid(max_price=25), auction(600, 500), broken)
    looped = chain((100, 10), (300, 20))
    looped[100]["prev"] = 300
    expect_error(plan_exit, 0, bid(start=50, max_price=5), auction(600, 300), looped)
    expect_error(plan_exit, 0, bid(start=200, max_price=15), auction(600, 500), good)  # start not a checkpoint
    expect_error(plan_exit, 0, bid(max_price=5), auction(600, 500), good)  # never above clearing


def test_rejects_bad_types():
    cps = chain((100, 10))
    expect_error(plan_exit, -1, bid(), auction(600, 100), cps)
    expect_error(plan_exit, 0, bid(max_price="1000"), auction(600, 100), cps)
    expect_error(plan_exit, 0, bid(), auction(600, 100, graduated="yes"), cps)


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} exit-planning tests passed")


if __name__ == "__main__":
    main()
