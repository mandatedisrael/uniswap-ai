#!/usr/bin/env python3
"""
CCA Supply Schedule - Core Logic

Pure logic for generating and encoding supply schedules for
Continuous Clearing Auction (CCA) contracts using a normalized convex curve.

This module has no external dependencies (no mcp, no pydantic) so it can be
tested without installing the MCP server requirements.
"""

from typing import Optional

# Target total supply in mps units
TOTAL_TARGET = 10_000_000  # 1e7

# Default configuration (from Notion doc)
DEFAULT_NUM_STEPS = 12  # Number of steps for gradual release
DEFAULT_FINAL_BLOCK_PCT = 0.30  # ~30% reserved for final block
DEFAULT_ALPHA = 1.2  # Convexity exponent for normalized curve C(t) = t^alpha

# Precision targets, in percentage points of TOTAL_TARGET. A schedule whose
# single-rate steps meet both is returned as is; otherwise each step is split
# into two sub-steps that release its exact share.
STEP_TOLERANCE_PCT = 0.1  # max deviation of a step's share from the ideal
FINAL_TOLERANCE_PCT = 0.5  # max deviation of the final block from final_block_pct


def step_boundaries(
    auction_blocks: int,
    num_steps: int = DEFAULT_NUM_STEPS,
    final_block_pct: float = DEFAULT_FINAL_BLOCK_PCT,
    alpha: float = DEFAULT_ALPHA,
    round_to_nearest: Optional[int] = None,
) -> list[int]:
    """
    Block boundaries of the num_steps equal-token steps, from 0 to auction_blocks.

    Uses the normalized convex curve C(t) = t^alpha. Equal token amounts per
    step mean cumulative fraction i/num_steps of the main supply is released at
    t_i = C^{-1}(i/num_steps) = (i/num_steps)^(1/alpha). Because alpha > 1,
    early steps span more blocks (lower mps) than later ones (higher mps).
    Offsets are relative to the end of any prebid period.
    """
    main_supply_pct = 1.0 - final_block_pct
    step_tokens_pct = main_supply_pct / num_steps
    time_boundaries = [0.0]  # t_0 = 0
    for i in range(1, num_steps + 1):
        # Cumulative fraction of main supply at step i (normalized to [0,1]).
        # Kept in this form so boundaries match earlier releases bit for bit.
        cum_pct = i * step_tokens_pct / main_supply_pct
        time_boundaries.append(cum_pct ** (1.0 / alpha))

    # Convert normalized times [0,1] to block numbers [0, auction_blocks]
    block_boundaries = [round(t * auction_blocks) for t in time_boundaries]

    # Optional rounding to nearest N blocks (Step 2 in Notion doc)
    if round_to_nearest is not None and round_to_nearest > 0:
        block_boundaries = [
            round(b / round_to_nearest) * round_to_nearest
            for b in block_boundaries
        ]
        # Ensure last boundary is exactly auction_blocks
        block_boundaries[-1] = auction_blocks

    return block_boundaries


def _single_rate_steps(boundaries: list[int], step_tokens: float) -> list[dict[str, int]]:
    """One element per step, with mps = round(step_tokens / duration), at least 1."""
    steps = []
    for start, end in zip(boundaries, boundaries[1:]):
        duration = end - start
        mps = max(1, round(step_tokens / duration))
        steps.append({"mps": mps, "blockDelta": duration})
    return steps


def _split_rate_steps(boundaries: list[int], main_tokens: int) -> list[dict[str, int]]:
    """
    One or two elements per step, so each step releases its exact token target.

    Step i must release target_i whole mps over d blocks. Writing
    target_i = n * d + r with 0 <= r < d, the step runs n mps for d - r blocks
    and then n + 1 mps for r blocks (the second element is dropped when r = 0).
    The step's block range does not change, and the rate never falls inside a
    step. When the step's average rate is below 1 mps per block, n is 0 and the
    first part of the step releases nothing.

    Targets come from rounding the cumulative share, round(i * main_tokens /
    num_steps), so they add up to exactly main_tokens. Neighbouring elements
    with the same rate are merged, since each element costs gas on deployment
    and when the auction advances past it.
    """
    num_steps = len(boundaries) - 1

    def cumulative(i: int) -> int:
        # round(i * main_tokens / num_steps), in exact integer arithmetic
        return (2 * i * main_tokens + num_steps) // (2 * num_steps)

    steps: list[dict[str, int]] = []

    def append(mps: int, blocks: int) -> None:
        if steps and steps[-1]["mps"] == mps:
            steps[-1]["blockDelta"] += blocks
        else:
            steps.append({"mps": mps, "blockDelta": blocks})

    for i in range(num_steps):
        duration = boundaries[i + 1] - boundaries[i]
        target = cumulative(i + 1) - cumulative(i)
        low, extra = divmod(target, duration)
        append(low, duration - extra)
        if extra:
            append(low + 1, extra)
    return steps


def _within_tolerance(
    steps: list[dict[str, int]],
    step_tokens: float,
    final_tokens: float,
) -> bool:
    """True if every single-rate step and the final block meet the precision targets."""
    # The small slack keeps a deviation of exactly the tolerance inside it,
    # despite float error in step_tokens.
    step_limit = STEP_TOLERANCE_PCT / 100 * TOTAL_TARGET + 1e-6
    final_limit = FINAL_TOLERANCE_PCT / 100 * TOTAL_TARGET + 1e-6
    if any(abs(s["mps"] * s["blockDelta"] - step_tokens) > step_limit for s in steps):
        return False
    actual_final = TOTAL_TARGET - sum(s["mps"] * s["blockDelta"] for s in steps)
    return abs(actual_final - final_tokens) <= final_limit


def generate_schedule(
    auction_blocks: int,
    prebid_blocks: int = 0,
    num_steps: int = DEFAULT_NUM_STEPS,
    final_block_pct: float = DEFAULT_FINAL_BLOCK_PCT,
    alpha: float = DEFAULT_ALPHA,
    round_to_nearest: Optional[int] = None
) -> list[dict[str, int]]:
    """
    Generate supply schedule using normalized convex curve.

    Algorithm:
        1. Reserve final_block_pct (default 30%) for final block
        2. Distribute remaining supply equally across num_steps (default 12)
        3. Each step releases EQUAL token amounts
        4. Time boundaries calculated from normalized curve C(t) = t^alpha
        5. Block durations DECREASE over time (convex curve property)
        6. Optional rounding of block boundaries to round numbers
        7. Each step first gets one whole-number rate. If a step then misses
           its share by more than STEP_TOLERANCE_PCT, or the final block
           misses final_block_pct by more than FINAL_TOLERANCE_PCT, every step
           is split into two sub-steps with rates n and n + 1 that release its
           exact share (see _split_rate_steps)

    The key insight: equal token amounts + convex supply curve = decreasing time intervals.

    Step 7 matters on fast chains such as Base and Arbitrum, where a long
    auction has so many blocks that a step's rate is only a few mps and
    rounding it skews the curve. Schedules that already meet the targets keep
    one element per step.

    Args:
        auction_blocks: Total number of blocks for the auction
        prebid_blocks: Number of blocks for prebid period (0 mps)
        num_steps: Number of steps for gradual release (default: 12)
        final_block_pct: Percentage of supply for final block (default: 0.30)
        alpha: Convexity exponent for curve C(t) = t^alpha (default: 1.2)
        round_to_nearest: Round step boundaries to nearest N blocks (optional).
            Split points inside a step are not rounded.

    Returns:
        List of dicts with 'mps' and 'blockDelta' keys

    Raises:
        ValueError: If a step would span zero or fewer blocks (the CCA contract
            rejects a blockDelta of 0), or the total is not TOTAL_TARGET
    """
    schedule = []

    # Add prebid period if specified
    if prebid_blocks > 0:
        schedule.append({"mps": 0, "blockDelta": prebid_blocks})

    # Calculate token amount per step (equal distribution)
    main_supply_pct = 1.0 - final_block_pct  # e.g., 0.70 for 30% final block
    step_tokens = main_supply_pct / num_steps * TOTAL_TARGET  # e.g., 583,333.33 mps
    boundaries = step_boundaries(
        auction_blocks, num_steps, final_block_pct, alpha, round_to_nearest
    )
    for i, (start, end) in enumerate(zip(boundaries, boundaries[1:])):
        if end <= start:
            raise ValueError(
                f"Step {i + 1} spans {end - start} blocks, but the CCA contract requires "
                f"every blockDelta to be at least 1. Use a longer auction, fewer steps "
                f"(num_steps={num_steps}) or a smaller round_to_nearest ({round_to_nearest})."
            )

    steps = _single_rate_steps(boundaries, step_tokens)
    if not _within_tolerance(steps, step_tokens, final_block_pct * TOTAL_TARGET):
        steps = _split_rate_steps(boundaries, round(main_supply_pct * TOTAL_TARGET))
    schedule.extend(steps)

    # Final block gets remainder to hit exactly TOTAL_TARGET
    final_tokens = TOTAL_TARGET - sum(s["mps"] * s["blockDelta"] for s in steps)
    schedule.append({"mps": final_tokens, "blockDelta": 1})

    # Validate the exact total the CCA contract checks: sum(mps * blockDelta)
    actual_total = sum(entry["mps"] * entry["blockDelta"] for entry in schedule)
    if actual_total != TOTAL_TARGET:
        raise ValueError(
            f"Schedule totals {actual_total} MPS, expected {TOTAL_TARGET}."
        )

    return schedule


def encode_supply_schedule(schedule: list[dict[str, int]]) -> str:
    """
    Encode supply schedule to bytes for onchain deployment.

    For each {mps, blockDelta} element:
    - Create uint64 where:
      - First 24 bits: mps value (left padded)
      - Next 40 bits: blockDelta value (left padded)
    - Pack all uint64s together (like Solidity's abi.encodePacked)

    Args:
        schedule: List of dicts with 'mps' and 'blockDelta' keys

    Returns:
        Hex string with 0x prefix representing packed bytes

    Raises:
        ValueError: If mps exceeds 24-bit max or blockDelta exceeds 40-bit max
    """
    # Bit layout per uint64 (matching Solidity's parse function):
    #   [  24 bits: mps  |  40 bits: blockDelta  ] = 64 bits total
    # Solidity unpacks via: mps = uint24(bytes3(data)), blockDelta = uint40(uint64(data))
    MPS_BITS = 24
    BLOCK_DELTA_BITS = 40
    MPS_MAX = 2**MPS_BITS - 1          # 16,777,215
    BLOCK_DELTA_MAX = 2**BLOCK_DELTA_BITS - 1  # 1,099,511,627,775

    encoded_bytes = b''

    for item in schedule:
        mps = item['mps']
        block_delta = item['blockDelta']

        # Validate bounds against bit-width constraints
        if mps > MPS_MAX:
            raise ValueError(f"mps {mps} exceeds {MPS_BITS}-bit max ({MPS_MAX})")
        if block_delta > BLOCK_DELTA_MAX:
            raise ValueError(f"blockDelta {block_delta} exceeds {BLOCK_DELTA_BITS}-bit max ({BLOCK_DELTA_MAX})")

        # Pack into uint64: mps in upper 24 bits, blockDelta in lower 40 bits
        packed = (mps << BLOCK_DELTA_BITS) | block_delta

        # Convert to 8 bytes (big-endian) for abi.encodePacked compatibility
        encoded_bytes += packed.to_bytes(8, byteorder='big')

    # Return as hex string with 0x prefix
    return '0x' + encoded_bytes.hex()
