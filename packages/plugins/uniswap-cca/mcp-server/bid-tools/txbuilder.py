"""
Build unsigned CCA transactions: the bid (with any Permit2 approvals it needs),
exits, claims, and checkpoint().

Nothing here signs or sends. Each step is {to, value, data, signature, args,
description}; the agent simulates it with eth_call and the user signs it with
their own wallet.

Selectors were computed with `cast sig`; test_txbuilder.py checks the encoder
against `cast calldata` output.
"""

from logic import PERMIT2, ZERO_ADDRESS, _check_uint, is_address

SELECTORS = {
    "submitBid(uint256,uint128,address,uint256,bytes)": "a52c8728",
    "exitBid(uint256)": "8e4deb17",
    "exitPartiallyFilledBid(uint256,uint64,uint64)": "36dec5f2",
    "claimTokens(uint256)": "46e04a2f",
    "claimTokensBatch(address,uint256[])": "b8f163d6",
    "checkpoint()": "c2c4c5c1",
    "approve(address,uint256)": "095ea7b3",  # ERC-20
    "approve(address,address,uint160,uint48)": "87517c45",  # Permit2
}

MAX_TICK_PTR = (1 << 256) - 1  # nextActiveTickPrice() when no tick is above the clearing price
DEFAULT_PERMIT2_EXPIRY_SECONDS = 3600
# An existing Permit2 approval is reused only if it outlives the bid's likely
# confirmation by this much; otherwise submitBid could revert with AllowanceExpired.
MIN_PERMIT2_REMAINING_SECONDS = 600


def units_to_decimal(amount: int, decimals: int) -> str:
    """Exact decimal string for a raw amount, e.g. (1500000, 6) -> '1.5'."""
    whole, frac = divmod(amount, 10 ** decimals)
    frac_text = str(frac).rjust(decimals, "0").rstrip("0") if decimals else ""
    return f"{whole}.{frac_text}" if frac_text else str(whole)


def _word_uint(value: int, bits: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value >> bits:
        raise ValueError(f"value does not fit in uint{bits}")
    return value.to_bytes(32, "big").hex()


def _word_address(value: str) -> str:
    if not is_address(value):
        raise ValueError("invalid address")
    return "0" * 24 + value[2:].lower()


def encode_call(signature: str, args: list) -> str:
    """ABI-encode a call for the fixed set of signatures in SELECTORS."""
    if signature not in SELECTORS:
        raise ValueError(f"unsupported function: {signature}")
    types = signature[signature.index("(") + 1:-1].split(",") if not signature.endswith("()") else []
    if len(types) != len(args):
        raise ValueError("wrong number of arguments")
    head, tail = [], []
    head_size = 32 * len(types)
    for kind, value in zip(types, args):
        if kind == "address":
            head.append(_word_address(value))
        elif kind.startswith("uint") and not kind.endswith("[]"):
            head.append(_word_uint(value, int(kind[4:])))
        elif kind == "bytes":
            if not isinstance(value, str) or not value.startswith("0x") or len(value) % 2:
                raise ValueError("bytes must be 0x-prefixed even-length hex")
            raw = bytes.fromhex(value[2:])
            head.append(_word_uint(head_size + sum(len(t) for t in tail) // 2, 256))
            padded = raw + b"\0" * (-len(raw) % 32)
            tail.append(_word_uint(len(raw), 256) + padded.hex())
        elif kind == "uint256[]":
            if not isinstance(value, list):
                raise ValueError("uint256[] must be a list")
            head.append(_word_uint(head_size + sum(len(t) for t in tail) // 2, 256))
            tail.append(_word_uint(len(value), 256) + "".join(_word_uint(v, 256) for v in value))
        else:
            raise ValueError(f"unsupported type: {kind}")
    return "0x" + SELECTORS[signature] + "".join(head) + "".join(tail)


def _step(to: str, signature: str, args: list, description: str, value: int = 0) -> dict:
    return {
        "to": to,
        "value": value,
        "data": encode_call(signature, args),
        "signature": signature,
        "args": args,
        "description": description,
    }


def prev_tick_hint(max_price_q96: int, floor_price_q96: int, next_active_tick_price_q96: int) -> int:
    """
    An initialized tick below the bid's price, for the 5-argument submitBid.

    Correctness does not depend on it (the contract walks forward from any
    initialized tick below the price), only gas does. The next active tick is
    initialized and is the closest known tick to the clearing price.
    """
    if floor_price_q96 < next_active_tick_price_q96 < max_price_q96 and next_active_tick_price_q96 != MAX_TICK_PTR:
        return next_active_tick_price_q96
    return floor_price_q96


def build_bid(params: dict) -> dict:
    """
    Build the transactions for one bid.

    params:
      auction, currency, sender, owner (addresses; currency zero = native),
      amount (raw currency units, uint128), currency_decimals,
      sender_balance (the sender's raw balance of the currency, native or ERC-20),
      max_price_q96 (already tick-aligned), floor_price_q96, next_active_tick_price_q96,
      hook_data (0x hex, default "0x"),
      for ERC-20 currencies: erc20_allowance_to_permit2, permit2_amount,
      permit2_expiration, current_timestamp.

    Returns {"steps": [...], "warnings": [...], "amount": human decimal string}.
    Show the human amount to the user to confirm: a wrong power of ten in the raw
    amount is the costliest mistake a bid can make.
    """
    for key in ["auction", "currency", "sender", "owner"]:
        if not is_address(params.get(key)):
            raise ValueError(f"{key} must be an address")
    auction, currency = params["auction"], params["currency"]
    sender, owner = params["sender"], params["owner"]
    amount = params.get("amount")
    _check_uint("amount", amount)
    if amount == 0 or amount >> 128:
        raise ValueError("amount must be between 1 and 2**128 - 1")
    for key in ["max_price_q96", "floor_price_q96", "next_active_tick_price_q96", "sender_balance"]:
        _check_uint(key, params.get(key))
    decimals = params.get("currency_decimals")
    if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 36:
        raise ValueError("currency_decimals must be an integer from 0 to 36")
    if params["sender_balance"] < amount:
        raise ValueError("the sender's currency balance is below the bid amount")
    hook_data = params.get("hook_data") or "0x"

    warnings = []
    if owner.lower() != sender.lower():
        warnings.append(f"The bid's owner {owner} is not the sender {sender}. The owner receives the tokens and "
                        "every refund. Continue only if the user controls the owner address.")
    if owner.lower() == ZERO_ADDRESS:
        raise ValueError("owner cannot be the zero address")

    steps = []
    native = currency.lower() == ZERO_ADDRESS
    if not native:
        if amount >> 160:
            raise ValueError("amount does not fit Permit2's 160-bit amount")
        for key in ["erc20_allowance_to_permit2", "permit2_amount", "permit2_expiration", "current_timestamp"]:
            _check_uint(key, params.get(key))
        erc20_allowance = params["erc20_allowance_to_permit2"]
        if erc20_allowance < amount:
            if erc20_allowance != 0:
                # Some tokens (USDT on Ethereum) reject changing a non-zero allowance to another non-zero value.
                steps.append(_step(currency, "approve(address,uint256)", [PERMIT2, 0],
                                   "Reset the currency's allowance to Permit2 to zero."))
            steps.append(_step(currency, "approve(address,uint256)", [PERMIT2, amount],
                               "Allow Permit2 to move exactly the bid amount of the currency."))
        now = params["current_timestamp"]
        if params["permit2_amount"] < amount or params["permit2_expiration"] < now + MIN_PERMIT2_REMAINING_SECONDS:
            expiry = now + int(params.get("permit2_expiry_seconds") or DEFAULT_PERMIT2_EXPIRY_SECONDS)
            steps.append(_step(PERMIT2, "approve(address,address,uint160,uint48)", [currency, auction, amount, expiry],
                               "Allow this auction to pull exactly the bid amount through Permit2, expiring "
                               f"{int(params.get('permit2_expiry_seconds') or DEFAULT_PERMIT2_EXPIRY_SECONDS)} seconds from now."))
    hint = prev_tick_hint(params["max_price_q96"], params["floor_price_q96"], params["next_active_tick_price_q96"])
    steps.append(_step(auction, "submitBid(uint256,uint128,address,uint256,bytes)",
                       [params["max_price_q96"], amount, owner, hint, hook_data],
                       "Submit the bid." + (" Send exactly the bid amount as the transaction value." if native else ""),
                       value=amount if native else 0))
    if native:
        warnings.append("The sender also pays gas in the native currency, on top of the bid amount.")
    return {"steps": steps, "warnings": warnings, "amount": units_to_decimal(amount, decimals)}


def build_from_plan(auction: str, plan: dict) -> dict:
    """Turn a plan_exit result into an unsigned transaction, or None when there is nothing to send."""
    if not is_address(auction):
        raise ValueError("auction must be an address")
    if plan.get("call") is None:
        return None
    return _step(auction, plan["call"], plan["args"], plan["reason"])


def build_claim_batch(auction: str, owner: str, bid_ids: list) -> dict:
    """One claimTokensBatch for several exited bids of the same owner."""
    if not is_address(auction) or not is_address(owner):
        raise ValueError("auction and owner must be addresses")
    if not bid_ids or len(set(bid_ids)) != len(bid_ids):
        raise ValueError("bid_ids must be a non-empty list without duplicates")
    return _step(auction, "claimTokensBatch(address,uint256[])", [owner, list(bid_ids)],
                 f"Claim tokens for {len(bid_ids)} exited bids in one transaction.")
