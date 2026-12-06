#!/usr/bin/env python3
"""Tests for monitor.py: one monitoring check of a wallet's bids."""

from logic import price_to_q96
from monitor import monitor_bids

Q = 1 << 96


def expect_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError(f"{fn.__name__}{args!r} did not raise")


def auction(current, **overrides):
    state = {"current_block": current, "start_block": 100, "end_block": 1000, "claim_block": 1100,
             "clearing_price": 10 * Q, "currency_raised": 50, "required_currency_raised": 100,
             "graduated": False, "seconds_per_block": "0.2"}
    state.update(overrides)
    return state


def bid(bid_id, max_price, exited_block=0, tokens_filled=0):
    return {"bid_id": bid_id, "max_price": max_price, "exited_block": exited_block, "tokens_filled": tokens_filled}


BIDS = [bid(0, 12 * Q), bid(1, 10 * Q), bid(2, 8 * Q)]


def by_id(report):
    return {r["bid_id"]: r for r in report["bids"]}


def test_live_positions():
    r = monitor_bids(auction(500), BIDS)
    b = by_id(r)
    assert r["phase"] == "live" and r["alerts"] == [] and r["stop"] is False
    assert [b[i]["status"] for i in "012"] == ["in_the_money", "at_clearing_price", "outbid"]
    assert b["2"]["action"] == "plan_exit" and b["0"]["action"] == "none"
    assert r["graduation"]["progress_percent"] == "50"


def test_time_uses_measured_block_time():
    r = monitor_bids(auction(500), BIDS)
    # 500 blocks at 0.2 s: 100 s, not the 1,000 s a 2 s assumption would give.
    assert r["time"]["to_end"] == {"blocks": 500, "seconds": 100, "human": "about 1 min"}
    assert monitor_bids(auction(500, seconds_per_block="12"), BIDS)["time"]["to_end"]["human"] == "about 1 h 40 min"


def test_next_check_tightens_near_the_end_and_lands_after_it():
    far = monitor_bids(auction(100, seconds_per_block="12"), BIDS)["next_check_seconds"]
    assert far == 1080  # a tenth of the 10,800 s left
    near = monitor_bids(auction(995, seconds_per_block="12"), BIDS)["next_check_seconds"]
    assert near == 60
    assert monitor_bids(auction(10, seconds_per_block="12"), BIDS)["next_check_seconds"] == 1080


def test_alerts_on_changes_only():
    first = monitor_bids(auction(500), BIDS)
    again = monitor_bids(auction(501), BIDS, first["snapshot"])
    assert again["alerts"] == []
    moved = monitor_bids(auction(502, clearing_price=11 * Q, graduated=True), BIDS, again["snapshot"])
    kinds = [(a["kind"], a.get("bid_id")) for a in moved["alerts"]]
    assert ("graduation", None) in kinds and ("bid_status", "1") in kinds
    assert by_id(moved)["1"]["status"] == "outbid"


def test_ending_soon_alerts_once():
    a = monitor_bids(auction(500, seconds_per_block="12"), BIDS)
    b = monitor_bids(auction(800, seconds_per_block="12"), BIDS, a["snapshot"])
    assert [x["kind"] for x in b["alerts"]] == ["ending_soon"]
    c = monitor_bids(auction(900, seconds_per_block="12"), BIDS, b["snapshot"])
    assert c["alerts"] == []


def test_after_the_end():
    ended = monitor_bids(auction(1050, graduated=True), BIDS)
    assert ended["phase"] == "ended" and ended["next_check_seconds"] == 0
    assert all(r["action"] == "plan_exit" for r in ended["bids"]) and "note" in ended["graduation"]
    exited = [bid(0, 12 * Q, exited_block=1001, tokens_filled=5), bid(2, 8 * Q, exited_block=1001)]
    waiting = monitor_bids(auction(1050, graduated=True), exited)
    assert waiting["next_check_seconds"] == 60 and by_id(waiting)["0"]["action"] == "wait"
    claim = monitor_bids(auction(1100, graduated=True), exited)
    assert claim["phase"] == "claimable" and by_id(claim)["0"]["action"] == "claim"
    assert claim["next_check_seconds"] == 0 and by_id(claim)["2"]["status"] == "done"


def test_reminds_instead_of_spinning_after_the_end():
    first = monitor_bids(auction(1050, graduated=True), BIDS)
    assert first["next_check_seconds"] == 0 and first["snapshot"]["pending"] == ["0", "1", "2"]
    again = monitor_bids(auction(1051, graduated=True), BIDS, first["snapshot"])
    assert again["next_check_seconds"] == 600
    # A newly actionable bid is news again.
    partial = dict(first["snapshot"], pending=["0", "1"])
    assert monitor_bids(auction(1052, graduated=True), BIDS, partial)["next_check_seconds"] == 0


def test_stops_when_everything_is_done():
    done = [bid(0, 12 * Q, exited_block=1001), bid(1, 10 * Q, exited_block=1001)]
    r = monitor_bids(auction(1200, graduated=True), done)
    assert r["stop"] is True and r["next_check_seconds"] is None


def test_not_started():
    r = monitor_bids(auction(50, seconds_per_block="12"), BIDS)
    assert r["phase"] == "not_started" and r["next_check_seconds"] == 600
    assert all(x["status"] == "waiting" for x in r["bids"])


def test_human_prices():
    floor = price_to_q96("0.5", 18, 18)
    assert floor * 2 == Q
    r = monitor_bids(auction(500, clearing_price=floor, token_decimals=18, currency_decimals=18),
                     [bid(0, 3 * floor)])
    assert r["clearing_price"]["human"] == "0.5" and r["bids"][0]["max_price_human"] == "1.5"


def test_zero_requirement_always_graduates():
    assert monitor_bids(auction(500, required_currency_raised=0), BIDS)["graduation"]["progress_percent"] == "100"


def test_rejects_bad_input():
    expect_error(monitor_bids, auction(500, graduated="no"), BIDS)
    expect_error(monitor_bids, auction(500, seconds_per_block="0"), BIDS)
    expect_error(monitor_bids, auction(500, end_block=50), BIDS)
    expect_error(monitor_bids, auction(500), [])
    expect_error(monitor_bids, auction(500), [bid(0, Q), bid(0, Q)])
    expect_error(monitor_bids, auction(500), BIDS, "snapshot")
    expect_error(monitor_bids, auction(500), BIDS, {"bids": ["7"]})
    expect_error(monitor_bids, auction(500), BIDS, {"bids": {"7": 1}})
    expect_error(monitor_bids, auction(500), BIDS, {"pending": "0"})
    expect_error(monitor_bids, auction(500), BIDS, {"graduated": "yes"})


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print(f"  ✓ {name}")
    print(f"\n✓ All {len(tests)} monitoring tests passed")


if __name__ == "__main__":
    main()
