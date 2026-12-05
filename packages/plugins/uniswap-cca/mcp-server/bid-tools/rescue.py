"""
Plan the recovery of every bid one wallet owns in one auction.

Each bid is planned with plan_exit. The result is one ordered list of unsigned
transactions: every exit, then a single claim for all bids that will hold
tokens. Exits and claims are permissionless, so anyone may send them, but
refunds and tokens always go to the bid's owner.
"""

from exits import final_state, plan_exit
from logic import is_address
from txbuilder import build_claim_batch, build_from_plan

EXIT_ACTIONS = ("exit", "exit_partial")


def plan_rescue(auction_address: str, owner: str, auction: dict, checkpoints: dict, bids: list) -> dict:
    """
    bids: [{"bid_id", "owner", "start_block", "exited_block", "max_price", "tokens_filled"}],
          as returned by decode_bid_scan. Every bid must belong to owner.
    auction, checkpoints: as for plan_exit; walk back until a checkpoint priced
          below the lowest max_price among the bids not exited yet, or the earliest
          start_block among them. Exited bids need no checkpoints.

    Returns {"status", "steps", "plans", "summary"} where status is
    ready (steps to sign), checkpoint_first (send or fork-simulate checkpoint(),
    then plan again), wait (nothing to send yet) or done (nothing left).
    """
    if not is_address(auction_address) or not is_address(owner):
        raise ValueError("auction_address and owner must be addresses")
    if not isinstance(bids, list) or not bids:
        raise ValueError("bids must be a non-empty list")
    ids = [b.get("bid_id") for b in bids]
    if len(set(ids)) != len(ids):
        raise ValueError("bids contain a duplicate bid_id")
    for b in bids:
        if not isinstance(b.get("owner"), str) or b["owner"].lower() != owner.lower():
            # claimTokensBatch reverts with BatchClaimDifferentOwner for a foreign bid.
            raise ValueError(f"bid {b.get('bid_id')} is not owned by {owner}")

    plans = []
    for b in sorted(bids, key=lambda b: b["bid_id"]):
        plan = plan_exit(b["bid_id"], b, auction, checkpoints)
        plans.append({"bid_id": b["bid_id"], **plan})

    def summary():
        counts = {}
        for p in plans:
            counts[p["action"]] = counts.get(p["action"], 0) + 1
        return counts

    if any(p["action"] == "checkpoint_first" for p in plans):
        step = build_from_plan(auction_address, {"call": "checkpoint()", "args": [],
                                                 "reason": "Record the auction's latest checkpoint, then plan again."})
        return {"status": "checkpoint_first", "steps": [step], "plans": plans, "summary": summary()}

    steps = [build_from_plan(auction_address, p) for p in plans if p["action"] in EXIT_ACTIONS]

    # Claims: bids already exited with tokens, plus bids exited by the steps above.
    # A claim of a bid that filled nothing does nothing, so including exits is safe.
    _, graduated, _ = final_state(auction)
    ended = auction["current_block"] >= auction["end_block"]
    claim_ids = [p["bid_id"] for p in plans
                 if p["action"] == "claim" or (graduated and ended and p["action"] in EXIT_ACTIONS)]
    claim_note = None
    if claim_ids:
        if auction["current_block"] < auction["claim_block"]:
            claim_note = f"Tokens can be claimed from block {auction['claim_block']}; plan again then."
        else:
            if len(claim_ids) == 1:
                claim = build_from_plan(auction_address, {"call": "claimTokens(uint256)", "args": claim_ids,
                                                          "reason": "Claim the filled tokens."})
            else:
                claim = build_claim_batch(auction_address, owner, claim_ids)
            if steps:
                claim["description"] += " Send it only after the exits above are mined."
            steps.append(claim)

    if steps:
        status = "ready"
    elif claim_note or any(p["action"] == "wait" for p in plans):
        status = "wait"
    else:
        status = "done"
    result = {"status": status, "steps": steps, "plans": plans, "summary": summary()}
    if claim_note:
        result["note"] = claim_note
    return result
