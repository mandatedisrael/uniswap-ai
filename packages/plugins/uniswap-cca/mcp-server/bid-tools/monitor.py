"""
One monitoring check for a wallet's bids in one auction.

monitor_bids turns freshly read state into a report: the auction's phase, each
bid's position against the clearing price, graduation progress, time left, what
changed since the previous check, and when to check next. It returns a snapshot
to pass back on the next check, so a monitoring loop keeps no state of its own.

It only reports. The next transaction for any bid comes from plan_exit.
"""

from fractions import Fraction

from logic import _check_uint, format_decimal, q96_to_price

ENDING_SOON_SECONDS = 3600
MIN_CHECK_SECONDS = 60
MAX_CHECK_SECONDS = 3600
# Once the user has been told to act, remind them at this pace instead of re-checking at once.
REMIND_SECONDS = 600

LIVE_STATUSES = ("in_the_money", "at_clearing_price", "outbid")


def _duration(seconds) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"about {minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"about {hours} h {minutes} min" if minutes else f"about {hours} h"
    return f"about {hours // 24} days {hours % 24} h"


def _clamp(value, low=MIN_CHECK_SECONDS, high=MAX_CHECK_SECONDS) -> int:
    return int(max(low, min(high, value)))


def _seconds_per_block(value) -> Fraction:
    try:
        spb = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise ValueError("seconds_per_block must be a positive decimal")
    if spb <= 0:
        raise ValueError("seconds_per_block must be a positive decimal")
    return spb


def _position(max_price: int, clearing: int) -> str:
    if max_price > clearing:
        return "in_the_money"
    if max_price == clearing:
        return "at_clearing_price"
    return "outbid"


def _check_snapshot(previous) -> None:
    if previous is None:
        return
    error = "previous must be the snapshot from the last check, unchanged, or null"
    if not isinstance(previous, dict):
        raise ValueError(error)
    old_bids = previous.get("bids", {})
    if not isinstance(old_bids, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in old_bids.items()):
        raise ValueError(error)
    pending = previous.get("pending", [])
    if not isinstance(pending, list) or not all(isinstance(i, str) for i in pending):
        raise ValueError(error)
    for key in ("graduated", "ending_soon"):
        if previous.get(key) is not None and not isinstance(previous.get(key), bool):
            raise ValueError(error)


def monitor_bids(auction: dict, bids: list, previous=None) -> dict:
    """
    auction: current_block, start_block, end_block, claim_block, clearing_price
             (Q96; while live, from simulating checkpoint()), currency_raised,
             required_currency_raised (ints), graduated (bool), seconds_per_block
             (measured, decimal string or Fraction); optional token_decimals and
             currency_decimals for human prices.
    bids:    [{"bid_id", "max_price", "exited_block", "tokens_filled"}] (ints).
    previous: the "snapshot" from the previous check, or None.

    Returns {"phase", "clearing_price", "graduation", "time", "bids", "alerts",
             "next_check_seconds", "stop", "snapshot"}.
    """
    for key in ["current_block", "start_block", "end_block", "claim_block", "clearing_price",
                "currency_raised", "required_currency_raised"]:
        _check_uint(key, auction.get(key))
    if not isinstance(auction.get("graduated"), bool):
        raise ValueError("graduated must be a boolean")
    current, start, end, claim = (auction[k] for k in ("current_block", "start_block", "end_block", "claim_block"))
    if not start < end <= claim:
        raise ValueError("expected start_block < end_block <= claim_block")
    spb = _seconds_per_block(auction.get("seconds_per_block"))
    if not isinstance(bids, list) or not bids:
        raise ValueError("bids must be a non-empty list")
    _check_snapshot(previous)

    token_dec, cur_dec = auction.get("token_decimals"), auction.get("currency_decimals")
    human = token_dec is not None and cur_dec is not None

    def price(q96):
        return format_decimal(q96_to_price(q96, token_dec, cur_dec), 8) if human else None

    if current < start:
        phase = "not_started"
    elif current < end:
        phase = "live"
    elif current < claim:
        phase = "ended"
    else:
        phase = "claimable"
    clearing = auction["clearing_price"]
    graduated = auction["graduated"]

    # Graduation: required_currency_raised of 0 means the auction always graduates.
    raised, required = auction["currency_raised"], auction["required_currency_raised"]
    progress = Fraction(100) if required == 0 else Fraction(raised * 100, required)
    graduation = {"graduated": graduated, "currency_raised": str(raised), "required": str(required),
                  "progress_percent": format_decimal(progress, 4)}
    if phase in ("ended", "claimable"):
        graduation["note"] = ("isGraduated() is settled only when the end block is checkpointed; confirm it as in "
                              "Step 11 before acting on it.")

    def until(block):
        blocks = max(0, block - current)
        secs = blocks * spb
        return {"blocks": blocks, "seconds": int(secs), "human": _duration(secs)}

    time = {"to_start": until(start), "to_end": until(end), "to_claim": until(claim)}
    seconds_to_end = time["to_end"]["seconds"]

    reports, seen = [], set()
    for b in bids:
        for key in ["bid_id", "max_price", "exited_block", "tokens_filled"]:
            _check_uint(key, b.get(key))
        if b["bid_id"] in seen:
            raise ValueError(f"duplicate bid_id {b['bid_id']}")
        seen.add(b["bid_id"])
        report = {"bid_id": str(b["bid_id"]), "max_price": str(b["max_price"])}
        if human:
            report["max_price_human"] = price(b["max_price"])
        if b["exited_block"] != 0:
            if b["tokens_filled"] == 0:
                report.update(status="done", action="none",
                              message="Exited, with no tokens left to claim (already claimed, or none filled).")
            elif phase == "claimable":
                report.update(status="exited", action="claim",
                              message="Exited with tokens to claim: claim them now (plan_exit or build_claim_batch).")
            else:
                report.update(status="exited", action="wait",
                              message=f"Exited; tokens can be claimed in {time['to_claim']['human']}.")
        elif phase == "not_started":
            report.update(status="waiting", action="none", message="The auction has not started yet.")
        else:
            position = _position(b["max_price"], clearing)
            report["status"] = position
            if phase == "live":
                report["action"] = "plan_exit" if position == "outbid" else "none"
                report["message"] = {
                    "in_the_money": "Filling: the max price is above the clearing price.",
                    "at_clearing_price": "At the clearing price: it may fill only partly.",
                    "outbid": "Outbid: the clearing price passed the max price, so the bid stops filling. Run "
                              "plan_exit to see whether it can exit now.",
                }[position]
            else:
                report["action"] = "plan_exit"
                report["message"] = "The auction has ended and this bid has not been exited: run plan_exit."
        reports.append(report)

    statuses = {r["bid_id"]: r["status"] for r in reports}
    pending_ids = sorted((r["bid_id"] for r in reports if r["action"] in ("plan_exit", "claim")), key=int)
    pending = bool(pending_ids)
    already_told = previous is not None and set(pending_ids) <= set(previous.get("pending", []))
    stop = all(r["status"] == "done" for r in reports)

    # When to look again.
    if stop:
        next_check = None
    elif pending and phase in ("ended", "claimable"):
        # Act now the first time; after that, remind at a steady pace until the user acts.
        next_check = REMIND_SECONDS if already_told else 0
    elif phase == "not_started":
        next_check = _clamp(time["to_start"]["seconds"])
    elif phase == "live":
        # Check more often as the end nears, and once just after it: the final
        # block can sell a large share of the supply and move the clearing price.
        next_check = min(_clamp(seconds_to_end / 10), seconds_to_end + MIN_CHECK_SECONDS)
        next_check = max(next_check, MIN_CHECK_SECONDS)
    else:  # ended, waiting for the claim block
        next_check = _clamp(time["to_claim"]["seconds"])

    ending_soon = phase == "live" and seconds_to_end <= ENDING_SOON_SECONDS
    alerts = []
    if previous is not None:
        if previous.get("phase") != phase:
            alerts.append({"kind": "phase", "message": f"The auction is now {phase.replace('_', ' ')}."})
        if previous.get("graduated") is not None and previous.get("graduated") != graduated:
            alerts.append({"kind": "graduation",
                           "message": "The auction has graduated." if graduated else "isGraduated() now reads false."})
        old = previous.get("bids") or {}
        for bid_id, status in statuses.items():
            before = old.get(bid_id)
            if before is None:
                alerts.append({"kind": "new_bid", "bid_id": bid_id, "message": f"Now watching bid {bid_id}."})
            elif before != status:
                alerts.append({"kind": "bid_status", "bid_id": bid_id,
                               "message": f"Bid {bid_id}: {before.replace('_', ' ')} -> {status.replace('_', ' ')}."})
        if ending_soon and not previous.get("ending_soon"):
            alerts.append({"kind": "ending_soon",
                           "message": f"The auction ends in {time['to_end']['human']}."})

    return {
        "phase": phase,
        "clearing_price": {"q96": str(clearing), **({"human": price(clearing)} if human else {})},
        "graduation": graduation,
        "time": time,
        "bids": reports,
        "alerts": alerts,
        "next_check_seconds": next_check,
        "stop": stop,
        "snapshot": {"phase": phase, "graduated": graduated, "ending_soon": ending_soon, "bids": statuses,
                     "pending": pending_ids},
    }
