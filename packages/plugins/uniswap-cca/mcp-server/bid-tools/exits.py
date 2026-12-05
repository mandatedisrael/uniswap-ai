"""
Decide how and when a CCA bid can be exited and claimed, and compute the
checkpoint hints exitPartiallyFilledBid needs.

Mirrors ContinuousClearingAuction v2.1.0 (identical in v1.0.0 to v2.0.0):

- exitBid(bidId): only at or after the end block. Full refund if the auction
  did not graduate; otherwise only when maxPrice > final clearing price.
- exitPartiallyFilledBid(bidId, lastFullyFilledCheckpointBlock, outbidBlock):
  only after graduation (or a full refund after the end if it never graduates).
  lastFullyFilled: last checkpoint at or after the bid's start whose clearing
  price is < maxPrice and whose next checkpoint's price is >= maxPrice.
  outbidBlock: first checkpoint with clearing price > maxPrice (its previous
  checkpoint is <= maxPrice), or 0 when the final clearing price == maxPrice
  and the auction has ended.
- claimTokens(bidId): only after the claim block, after exit, and only if graduated.

Pure functions, no I/O. Checkpoints are read by the caller with
checkpoints(uint64) by walking `prev` back from lastCheckpointedBlock.
"""

from logic import _check_uint

MAX_BLOCK = (1 << 64) - 1  # the `next` of the latest checkpoint


def _ordered_chain(checkpoints: dict, last_block: int, start_block: int, max_price: int) -> list:
    """
    Follow `prev` back from last_block; return blocks in ascending order.

    Clearing prices never decrease, so the walk stops at the first checkpoint
    (going back) priced below max_price: every earlier one is below it too, and
    that checkpoint is the last-fully-filled hint. It also stops at the bid's
    start block. Callers only need to read checkpoints that far back.
    """
    chain = []
    block = last_block
    seen = set()
    while True:
        if block in seen:
            raise ValueError("checkpoint chain has a loop")
        seen.add(block)
        if block not in checkpoints:
            raise ValueError(f"checkpoint {block} is missing; read it with checkpoints(uint64)")
        chain.append(block)
        if checkpoints[block]["clearing_price"] < max_price or block <= start_block:
            break
        block = checkpoints[block]["prev"]
        if not block or block < start_block:
            break
    chain.reverse()
    if chain[0] < start_block or (chain[0] != start_block and checkpoints[chain[0]]["clearing_price"] >= max_price):
        raise ValueError("the bid's start block is not in the checkpoint chain")
    for older, newer in zip(chain, chain[1:]):
        if checkpoints[older]["next"] != newer or checkpoints[newer]["prev"] != older:
            raise ValueError("checkpoint prev/next links are inconsistent")
        if checkpoints[newer]["clearing_price"] < checkpoints[older]["clearing_price"]:
            raise ValueError("clearing price decreased between checkpoints; data is wrong")
    return chain


def _hints(chain: list, prices: dict, max_price: int):
    """Return (last_fully_filled_block, outbid_block or 0, first_at_or_above_block or None)."""
    last_below = None
    outbid = 0
    first_at_or_above = None
    for block in chain:
        price = prices[block]
        if price < max_price:
            last_below = block
        else:
            if first_at_or_above is None:
                first_at_or_above = block
            if price > max_price and outbid == 0:
                outbid = block
    return last_below, outbid, first_at_or_above


def final_state(auction: dict):
    """
    Return (known, graduated, final_price) for an auction state dict.

    Until the end block is checkpointed, isGraduated() reflects the last recorded
    checkpoint, not the final one. Seen on mainnet: auctions whose getter said
    "not graduated" graduated at the final checkpoint, so a refund exitBid planned
    from the getter reverted with CannotExitBid. For an ended auction whose end
    block is not checkpointed, the caller must pass final_graduated and
    final_clearing_price (read on a fork after checkpoint()); without them,
    known is False. final_price is None when no virtual end checkpoint is needed.
    """
    if auction["current_block"] < auction["end_block"] or auction["last_checkpointed_block"] == auction["end_block"]:
        return True, auction["graduated"], None
    final_price = auction.get("final_clearing_price")
    final_graduated = auction.get("final_graduated")
    if final_price is None or final_graduated is None:
        return False, auction["graduated"], None
    _check_uint("final_clearing_price", final_price)
    if not isinstance(final_graduated, bool):
        raise ValueError("final_graduated must be true or false")
    return True, final_graduated, final_price


def plan_exit(bid_id: int, bid: dict, auction: dict, checkpoints: dict) -> dict:
    """
    Decide the next step for one bid.

    bid: start_block, exited_block, max_price, tokens_filled (ints)
    auction: current_block, end_block, claim_block, last_checkpointed_block (ints),
             graduated (bool),
             optional final_clearing_price and final_graduated: the clearing price
             and isGraduated() after checkpoint() runs, from a local fork. Used only
             when the auction has ended but its end block is not checkpointed;
             without both, the plan is checkpoint_first.
             optional live_clearing_price: checkpoint()'s clearingPrice from
             eth_call while the auction is live.
    checkpoints: {block: {"clearing_price", "prev", "next"}}, read by walking
             `prev` back from last_checkpointed_block until a checkpoint priced
             below the bid's max price, or the bid's start block, is reached.

    Returns {"action", "call", "args", "reason"} where action is one of
    exit, exit_partial, claim, wait, checkpoint_first, done.
    """
    for key in ["start_block", "exited_block", "max_price", "tokens_filled"]:
        _check_uint(key, bid.get(key))
    for key in ["current_block", "end_block", "claim_block", "last_checkpointed_block"]:
        _check_uint(key, auction.get(key))
    _check_uint("bid_id", bid_id)
    if not isinstance(auction.get("graduated"), bool):
        raise ValueError("graduated must be true or false")

    current, end, claim = auction["current_block"], auction["end_block"], auction["claim_block"]
    graduated = auction["graduated"]
    max_price = bid["max_price"]

    def result(action, reason, call=None, args=None):
        return {"action": action, "call": call, "args": args or [], "reason": reason}

    # Already exited: only claiming is left.
    if bid["exited_block"] != 0:
        if not graduated:
            return result("done", "The bid was exited and refunded in full; the auction did not graduate.")
        if bid["tokens_filled"] == 0:
            return result("done", "The bid was exited and has no tokens to claim (already claimed, or none filled).")
        if current < claim:
            return result("wait", f"Tokens can be claimed from block {claim}.")
        return result("claim", "Claim the filled tokens.", "claimTokens(uint256)", [bid_id])

    ended = current >= end
    known, graduated, final_price = final_state(auction)
    if not known:
        return result("checkpoint_first", "The auction has ended but its final state is not recorded yet, so "
                                          "isGraduated() may be out of date. Send checkpoint() once (anyone may), "
                                          "then plan again.", "checkpoint()", [])

    if not graduated:
        if ended:
            return result("exit", "The auction ended without graduating, so the bid is refunded in full.",
                          "exitBid(uint256)", [bid_id])
        return result("wait", "Bids cannot be exited before the auction graduates. If it ends without "
                              f"graduating, the bid is refunded in full from block {end}.")

    chain = _ordered_chain(checkpoints, auction["last_checkpointed_block"], bid["start_block"], max_price)
    prices = {block: checkpoints[block]["clearing_price"] for block in chain}

    if final_price is not None:
        # exitPartiallyFilledBid and exitBid both checkpoint the end block first,
        # so the final checkpoint exists by the time the hints are checked.
        if final_price < prices[chain[-1]]:
            raise ValueError("final_clearing_price is below the last checkpoint's price; data is wrong")
        chain.append(end)
        prices[end] = final_price

    last_below, outbid, first_at_or_above = _hints(chain, prices, max_price)
    if last_below is None:
        raise ValueError("no checkpoint below the bid's max price; a bid must start above the clearing price")

    if ended:
        final = prices[chain[-1]]
        if max_price > final:
            return result("exit", "The bid's max price is above the final clearing price, so it was fully filled.",
                          "exitBid(uint256)", [bid_id])
        if outbid:
            return result("exit_partial", "The bid was outbid during the auction.",
                          "exitPartiallyFilledBid(uint256,uint64,uint64)", [bid_id, last_below, outbid])
        return result("exit_partial", "The auction cleared exactly at the bid's max price, so it was partially filled.",
                      "exitPartiallyFilledBid(uint256,uint64,uint64)", [bid_id, last_below, 0])

    # Live and graduated: only an outbid bid can leave early.
    if outbid:
        return result("exit_partial", "The bid was outbid; it can be exited now and its unspent currency refunded.",
                      "exitPartiallyFilledBid(uint256,uint64,uint64)", [bid_id, last_below, outbid])
    live = auction.get("live_clearing_price")
    if live is not None:
        _check_uint("live_clearing_price", live)
        if live > max_price:
            return result("checkpoint_first", "The clearing price is above the bid's max price but no checkpoint "
                                              "records it yet. Anyone may call checkpoint(); then exit.",
                          "checkpoint()", [])
    if first_at_or_above is not None:
        return result("wait", "The clearing price equals the bid's max price, so the bid is partially filling. "
                              f"It can be exited after the end block ({end}), or earlier if it is outbid.")
    return result("wait", f"The bid is above the clearing price and active. It can be exited after the end block ({end}).")
