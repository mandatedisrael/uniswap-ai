"""
Find a wallet's bids in an auction without event logs.

Free public RPCs mostly refuse historical eth_getLogs, so instead the bids are read
directly: one Multicall3 aggregate3 call reads many `bids(uint256)` at once, and
the results are filtered by owner. Only eth_call is needed, which every RPC serves.

Multicall3 is at the same address, with the same code, on Ethereum, Base,
Unichain, Arbitrum and Sepolia (checked 2026-12).
"""

from logic import is_address

MULTICALL3 = "0xcA11bde05977b3631167028862bE2a173976CA11"
AGGREGATE3 = "82ad56cb"  # aggregate3((address,bool,bytes)[])
BIDS = "4423c5f1"  # bids(uint256)
MAX_SCAN = 500  # bids per call; about 15k gas each, well under eth_call gas caps
BID_FIELDS = ["start_block", "start_cumulative_mps", "exited_block", "max_price", "owner", "amount_q96", "tokens_filled"]


def _word(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def _check_count(name, value, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")


def build_bid_scan(auction: str, start_id: int, count: int) -> dict:
    """One aggregate3 call reading bids start_id .. start_id+count-1 (failures allowed)."""
    if not is_address(auction):
        raise ValueError("auction must be a 0x-prefixed 20-byte address")
    _check_count("start_id", start_id, 0, 2**64)
    _check_count("count", count, 1, MAX_SCAN)

    target = _word(int(auction, 16))
    tuples = []
    for bid_id in range(start_id, start_id + count):
        call = BIDS + _word(bid_id)  # 36 bytes, padded to 64
        tuples.append(target + _word(1) + _word(0x60) + _word(36) + call + "00" * 28)
    tuple_size = len(tuples[0]) // 2
    offsets = "".join(_word(32 * count + i * tuple_size) for i in range(count))
    data = "0x" + AGGREGATE3 + _word(0x20) + _word(count) + offsets + "".join(tuples)
    return {"to": MULTICALL3, "data": data, "value": "0", "first_bid_id": start_id, "count": count}


def _read_word(raw: bytes, offset: int) -> int:
    if offset + 32 > len(raw):
        raise ValueError("result is too short")
    return int.from_bytes(raw[offset:offset + 32], "big")


def decode_bid_scan(result: str, start_id: int, owner: str | None = None) -> dict:
    """
    Decode an aggregate3 result from build_bid_scan.

    Returns {"bids": [...], "read": n, "missing": [ids that reverted]}. A reverted
    read means the id does not exist yet (BidIdDoesNotExist), so the scan is done.
    With owner, only that owner's bids are returned.
    """
    if not isinstance(result, str) or not result.startswith("0x") or len(result) % 2:
        raise ValueError("result must be 0x-prefixed hex")
    _check_count("start_id", start_id, 0, 2**64)
    if owner is not None and not is_address(owner):
        raise ValueError("owner must be a 0x-prefixed 20-byte address")
    try:
        raw = bytes.fromhex(result[2:])
    except ValueError:
        raise ValueError("result must be 0x-prefixed hex") from None

    base = _read_word(raw, 0)
    count = _read_word(raw, base)
    if count > MAX_SCAN:
        raise ValueError("result has more entries than a scan can return")
    heads = base + 32
    bids, missing = [], []
    for i in range(count):
        item = heads + _read_word(raw, heads + 32 * i)
        success = _read_word(raw, item)
        data_at = item + _read_word(raw, item + 32)
        length = _read_word(raw, data_at)
        bid_id = start_id + i
        if success != 1 or length != 32 * len(BID_FIELDS):
            missing.append(bid_id)
            continue
        values = [_read_word(raw, data_at + 32 + 32 * j) for j in range(len(BID_FIELDS))]
        bid = dict(zip(BID_FIELDS, values))
        if bid["owner"] >= 1 << 160:
            raise ValueError(f"bid {bid_id} has an invalid owner word")
        bid["owner"] = "0x" + bid["owner"].to_bytes(20, "big").hex()
        bid["bid_id"] = bid_id
        if owner is None or bid["owner"] == owner.lower():
            bids.append(bid)
    return {"bids": bids, "read": count, "missing": missing}
