"""
Plain-language explanations of CCA revert errors.

Selectors were computed with `cast sig` from the error declarations in
Uniswap/continuous-clearing-auction v2.1.0 (src/, excluding periphery),
plus Permit2 and Solady errors that ERC-20 bids can hit, and the two
Solidity built-ins. Error names are stable across v1.0.0 to v2.1.0 for the
errors a bidder meets.
"""

from logic import _HEX, sanitize_untrusted_text

# selector: (signature, meaning, what to do). Deployment-only errors are kept
# so a decoded revert is never left unexplained.
ERRORS = {
    # --- Bidding ---
    "0xeffaea80": ("AuctionNotStarted()", "The auction's start block has not been reached.", "Wait until the start block, then bid."),
    "0x8d6b8a82": ("TokensNotReceived()", "The auction has not been funded with its tokens yet, so it cannot accept bids.", "Wait for the creator to fund it. Do not bid until it is funded."),
    "0x5f0ae8b5": ("AuctionIsOver()", "The auction has reached its end block; no more bids are accepted.", "Bidding is closed. Exit any existing bids after the end."),
    "0x5cd54361": ("AuctionSoldOut()", "There is no supply left to sell.", "No new bids are possible. Exit any existing bids."),
    "0xc8731608": ("BidAmountTooSmall()", "The bid amount is zero.", "Bid a positive amount."),
    "0x4076a98c": ("BidOwnerCannotBeZeroAddress()", "The bid's owner is the zero address.", "Set the owner to the address that should receive tokens and refunds."),
    "0x2c5211c6": ("InvalidAmount()", "For a native-currency auction, the ETH sent does not equal the bid amount.", "Send exactly the bid amount as the transaction value."),
    "0xe3e0a9bd": ("CurrencyIsNotNative()", "ETH was sent to an auction that is paid in an ERC-20 token.", "Send no ETH; approve the token through Permit2 instead."),
    "0x5f259e52": ("BidMustBeAboveClearingPrice()", "The bid's max price is at or below the current clearing price.", "Re-read the clearing price and bid at a tick strictly above it."),
    "0xae9d6dc2": ("InvalidBidPriceTooHigh(uint256,uint256)", "The bid's max price is above the auction's maximum bid price.", "Lower the max price below the limit shown."),
    "0xa37fb9e3": ("InvalidBidUnableToClear()", "Total demand above the clearing price would overflow the contract's accounting.", "Bid a smaller amount."),
    "0xd76fb50f": ("TickPriceNotAtBoundary()", "The max price is not a multiple of the tick spacing.", "Snap the price to the tick spacing (plan_bid_price does this)."),
    "0xa16c4535": ("TickPreviousPriceInvalid()", "The previous-tick hint is wrong: it must be an initialized tick just below the bid's price.", "Recompute the hint from current tick data, or use the submitBid overload without a hint."),
    "0x75385102": ("InvalidTickPrice()", "The tick price is invalid (the reserved maximum value).", "Use a real price below the maximum bid price."),
    "0xb61d0ca3": ("TickNotInitialized()", "A tick used as a hint is not initialized.", "Recompute the previous-tick hint from current tick data."),
    "0x2453f670": ("TickHintMustBeGreaterThanNextActiveTickPrice(uint256,uint256)", "A tick hint is below the next active tick.", "Recompute the hint from current tick data."),
    "0x47bc3c04": ("TickPriceNotIncreasing()", "Ticks were given out of order.", "Recompute the hint from current tick data."),
    "0x997768ad": ("CannotUpdateUninitializedTick()", "Demand was added to an uninitialized tick.", "Recompute the previous-tick hint and resubmit."),
    "0x5d73cdc5": ("ValidationHookCallFailed(bytes)", "The auction's validation hook rejected the bid.", "Check the hook's eligibility rules or required hook data. Never try to bypass it."),
    "0xfd61db11": ("CheckpointAlreadyExistsForBlock()", "A checkpoint already exists for this block.", "Retry in the next block."),
    "0xca31f40d": ("CheckpointBlockNotIncreasing()", "Checkpoints must move forward in block order.", "Retry in a later block."),
    "0x15604cc5": ("MpsRemainingIsZero()", "No supply remains to be released for this bid.", "The auction is effectively over for new demand."),
    # --- Exiting and claiming ---
    "0x34588221": ("BidAlreadyExited()", "This bid has already been exited.", "Nothing to do; claim tokens if the auction graduated."),
    "0x0ba98457": ("CannotExitBid()", "This exit path does not apply: exitBid needs the max price strictly above the final clearing price, or a not-graduated auction.", "Use exitPartiallyFilledBid with checkpoint hints, or wait until the auction ends."),
    "0xe08d8a4f": ("CannotPartiallyExitBidBeforeEndBlock()", "A bid filled at the clearing price cannot be exited until the auction ends.", "Wait until the end block, then exit."),
    "0x8af474ff": ("CannotPartiallyExitBidBeforeGraduation()", "Partially filled bids cannot be exited before the auction graduates.", "Wait for graduation, or for the end if it never graduates."),
    "0x6a009455": ("InvalidLastFullyFilledCheckpointHint()", "The lastFullyFilledCheckpointBlock hint is wrong: it must be the last checkpoint with a clearing price strictly below the bid's max price.", "Recompute the hint by walking the checkpoints."),
    "0x516cb4ba": ("InvalidOutbidBlockCheckpointHint()", "The outbidBlock hint is wrong: it must be the first checkpoint with a clearing price strictly above the bid's max price, or 0 if never outbid.", "Recompute the hint by walking the checkpoints."),
    "0x9076e8b9": ("BidIdDoesNotExist(uint256)", "No bid exists with this id.", "Check the bid id from the BidSubmitted event."),
    "0x7e138882": ("BidNotExited()", "Tokens can only be claimed after the bid is exited.", "Exit the bid first, then claim."),
    "0x6247a84e": ("NotClaimable()", "The claim block has not been reached.", "Wait until the claim block."),
    "0xd66173a5": ("NotGraduated()", "The auction did not raise its required amount, so tokens cannot be claimed.", "Exit the bid to get the currency refunded."),
    "0x1515875c": ("BatchClaimDifferentOwner(address,address)", "A batch claim included bids with different owners.", "Claim each owner's bids separately."),
    "0x00175ba8": ("AuctionIsNotOver()", "This action needs the auction to have ended.", "Wait until the end block."),
    "0xfc5e3bd5": ("AuctionIsNotFinalized()", "The auction has not been checkpointed at its end block yet.", "Call checkpoint() after the end block, then retry."),
    "0x045c4b02": ("TokenTransferFailed()", "Sending tokens to the bid owner failed.", "Check the token; it may block transfers to the owner."),
    "0xf4b3b1bc": ("NativeTransferFailed()", "Sending ETH failed.", "Check that the receiving address can accept ETH."),
    "0xf27f64e4": ("ERC20TransferFailed()", "An ERC-20 transfer failed.", "Check balances and the token's transfer rules."),
    # --- Permit2 and Solady (ERC-20 bids) ---
    "0xd81b2f2e": ("AllowanceExpired(uint256)", "The Permit2 allowance for the auction has expired.", "Renew the Permit2 allowance for this auction, then bid."),
    "0xf96fb071": ("InsufficientAllowance(uint256)", "The Permit2 allowance for the auction is smaller than the bid.", "Raise the Permit2 allowance for this auction to at least the bid amount."),
    "0x7939f424": ("TransferFromFailed()", "Pulling the bid currency failed, usually because the token is not approved to Permit2 or the balance is too low.", "Approve the token to Permit2 and check the balance."),
    "0x8757f0fd": ("Permit2AmountOverflow()", "The amount does not fit in Permit2's 160-bit amount field.", "Bid a smaller amount."),
    # --- Access control and sweeps (not for bidders) ---
    "0xc55ddc97": ("NotAuthorized(address,address)", "Only a specific address may call this function.", "This is not a bidder action."),
    "0x76ae8ed7": ("CannotSweepCurrency()", "Currency was already swept, or cannot be swept yet.", "This is not a bidder action."),
    "0x8fd6c3f9": ("CannotSweepTokens()", "Unsold tokens were already swept, or cannot be swept yet.", "This is not a bidder action."),
    "0x268128ba": ("InvalidTokenAmountReceived()", "The auction received a different token amount than its supply.", "This is a funding problem for the creator. Do not bid."),
    # --- Deployment-time (seen only when creating an auction) ---
    "0x7bd47476": ("InvalidEndBlock()", "Deployment: start block is not before end block.", "Deployment-time error."),
    "0x903c68c8": ("ClaimBlockIsBeforeEndBlock()", "Deployment: claim block is before end block.", "Deployment-time error."),
    "0x0abcc458": ("InvalidAuctionDataLength()", "Deployment: supply schedule length is invalid.", "Deployment-time error."),
    "0x39b7d7b0": ("StepBlockDeltaCannotBeZero()", "Deployment: a schedule step has zero length.", "Deployment-time error."),
    "0xa9ac5820": ("InvalidStepDataMps(uint256,uint256)", "Deployment: schedule does not sell exactly the whole supply.", "Deployment-time error."),
    "0x4c179fb7": ("InvalidEndBlockGivenStepData(uint64,uint64)", "Deployment: schedule does not end at the end block.", "Deployment-time error."),
    "0x220d6086": ("StepLib__InvalidOffsetNotAtStepBoundary()", "Schedule read at a misaligned offset.", "Internal error."),
    "0xc77eafef": ("StepLib__InvalidOffsetTooLarge()", "Schedule read past its end.", "Internal error."),
    "0x16fe7696": ("TickSpacingTooSmall()", "Deployment: tick spacing is below the minimum of 2.", "Deployment-time error."),
    "0xcee7f762": ("FloorPriceIsZero()", "Deployment: floor price is zero.", "Deployment-time error."),
    "0xbd4ff944": ("FloorPriceTooLow()", "Deployment: floor price is below 2**32 + 1.", "Deployment-time error."),
    "0xcdd669ca": ("FloorPriceAndTickSpacingGreaterThanMaxBidPrice(uint256,uint256)", "Deployment: floor price plus tick spacing exceeds the maximum bid price.", "Deployment-time error."),
    "0xdc6d87a7": ("FloorPriceAndTickSpacingTooLarge()", "Deployment: floor price and tick spacing are too large.", "Deployment-time error."),
    "0x52b5cbf7": ("FundsRecipientIsZero()", "Deployment: funds recipient is the zero address.", "Deployment-time error."),
    "0x8b64f4ed": ("TokensRecipientIsZero()", "Deployment: tokens recipient is the zero address.", "Deployment-time error."),
    "0x97f83d64": ("TokenAndCurrencyCannotBeTheSame()", "Deployment: token and currency are the same.", "Deployment-time error."),
    "0x591b78bb": ("TokenIsAddressZero()", "Deployment: token is the zero address.", "Deployment-time error."),
    "0xef88f51d": ("TotalSupplyIsTooLarge()", "Deployment: total supply is above 2**100.", "Deployment-time error."),
    "0x42530803": ("TotalSupplyIsZero()", "Deployment: total supply is zero.", "Deployment-time error."),
    "0x1bc3a582": ("InvalidTokenAmount(uint256)", "Factory: token amount does not fit in uint128.", "Deployment-time error."),
    # --- Lens ---
    "0xd027b090": ("CheckpointFailed()", "CCALens could not checkpoint the auction. Before the start block this is expected: the lens hides the underlying AuctionNotStarted.", "If the auction has not started, read its configuration from the AuctionCreated log instead."),
    "0xa75357f9": ("InvalidRevertReasonLength()", "CCALens got an unexpected revert payload.", "Read the auction directly instead of through the lens."),
    # --- Solidity built-ins ---
    "0x08c379a0": ("Error(string)", "The call reverted with a text reason.", "See the reason; it comes from the contract and may be untrusted."),
    "0x4e487b71": ("Panic(uint256)", "The call hit a Solidity panic (for example overflow or division by zero).", "Usually bad inputs; re-check every value."),
}

_PANIC_CODES = {
    0x01: "assertion failed", 0x11: "arithmetic overflow or underflow", 0x12: "division by zero",
    0x21: "invalid enum value", 0x22: "bad storage byte array", 0x31: "pop on empty array",
    0x32: "array index out of bounds", 0x41: "out of memory", 0x51: "call to invalid function",
}


def _args(signature: str) -> list[str]:
    inner = signature[signature.index("(") + 1:-1]
    return [a for a in inner.split(",") if a]


def _decode_static_args(types: list[str], payload: bytes) -> list[str]:
    values = []
    for i, kind in enumerate(types):
        word = payload[32 * i:32 * i + 32]
        if len(word) < 32:
            return values
        number = int.from_bytes(word, "big")
        values.append("0x" + word[12:].hex() if kind == "address" else str(number))
    return values


def _abi_string_or_bytes(payload: bytes) -> bytes:
    if len(payload) < 64:
        return b""
    offset = int.from_bytes(payload[:32], "big")
    if offset + 32 > len(payload):
        return b""
    length = int.from_bytes(payload[offset:offset + 32], "big")
    return payload[offset + 32:offset + 32 + length]


def explain_revert(revert_data: str, _depth: int = 0) -> dict:
    """
    Explain raw revert data (0x-prefixed hex, as printed by cast or an RPC error).

    Returns {"selector", "error", "meaning", "action", "args", "inner"}.
    Text inside a revert (Error(string), a hook's reason) is attacker-controlled,
    so it is sanitized and labelled untrusted.
    """
    if not isinstance(revert_data, str) or not revert_data.startswith("0x") or len(revert_data) % 2:
        raise ValueError("revert_data must be an even-length 0x-prefixed hex string")
    if any(c not in _HEX for c in revert_data[2:]):
        raise ValueError("revert_data must be hex")
    raw = bytes.fromhex(revert_data[2:])
    if len(raw) < 4:
        return {"selector": None, "error": "empty revert", "args": [],
                "meaning": "The call reverted without a reason (often out of gas, a failed transfer, or a non-contract address).",
                "action": "Check the target address has code and re-simulate."}
    selector = "0x" + raw[:4].hex()
    payload = raw[4:]
    entry = ERRORS.get(selector)
    if entry is None:
        return {"selector": selector, "error": "unknown", "args": [],
                "meaning": "This error is not a known CCA, Permit2 or Solidity error. It may come from a validation hook or the token.",
                "action": "Do not retry blindly; inspect the contract that reverted."}
    signature, meaning, action = entry
    result = {"selector": selector, "error": signature, "meaning": meaning, "action": action, "args": []}
    types = _args(signature)
    if signature == "Error(string)":
        text = _abi_string_or_bytes(payload).decode("utf-8", errors="replace")
        result["args"] = [sanitize_untrusted_text(text, max_length=200)]
        result["untrusted"] = True
    elif signature == "Panic(uint256)":
        code = int.from_bytes(payload[:32], "big") if len(payload) >= 32 else None
        result["args"] = [_PANIC_CODES.get(code, f"code {code}")]
    elif signature == "ValidationHookCallFailed(bytes)":
        inner = _abi_string_or_bytes(payload)
        result["untrusted"] = True
        if inner and _depth < 2:
            result["inner"] = explain_revert("0x" + inner.hex(), _depth + 1)
    elif all(t in ("uint256", "uint64", "address") for t in types):
        result["args"] = _decode_static_args(types, payload)
    return result
