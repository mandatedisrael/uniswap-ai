#!/usr/bin/env python3
"""
CCA Bid Tools MCP Server

Offline calculation tools for bidding in a Continuous Clearing Auction (CCA).
No network access, no keys, no shell: every tool is a pure function from logic.py.

Large integers (Q96 prices, supplies, raw amounts) are passed in and returned
as decimal strings, because JSON numbers above 2**53 lose precision in many clients.
"""

import json
import logging
from fractions import Fraction
from typing import Any

from mcp.server import Server
from mcp.types import TextContent, Tool

from errors import explain_revert
from logic import (
    analyze_schedule,
    check_bid_price,
    decode_auction_created,
    decode_steps,
    is_address,
    format_decimal,
    is_uint_string,
    lowest_valid_bid_price,
    align_to_tick,
    max_bid_price,
    price_to_q96,
    q96_to_price,
    vet_auction,
)

# Log to stderr only: stdout carries the MCP protocol.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger("cca-bid-tools")

server = Server("cca-bid-tools")

UINT = {"type": "string", "pattern": "^[0-9]{1,78}$", "description": "Unsigned integer as a decimal string"}
DECIMALS = {"type": "integer", "minimum": 0, "maximum": 36}
PRICE = {"type": "string", "pattern": "^[0-9]*\\.?[0-9]+$", "description": "Human price as a decimal string, currency per whole token"}


def _uint(arguments: dict, key: str, required: bool = True):
    value = arguments.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not is_uint_string(value):
        raise ValueError(f"{key} must be an unsigned integer given as a decimal string")
    return int(value)


def _int(arguments: dict, key: str) -> int:
    value = arguments.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value


def _jsonable(value: Any) -> Any:
    """Convert results to JSON: big ints and Fractions become strings."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Fraction):
        return format_decimal(value, 18)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _ok(result: dict) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(_jsonable(result), indent=2))]


def _error(tool: str, exc: Exception) -> list[TextContent]:
    logger.error("Error in %s: %s", tool, exc)
    # Only the exception message is returned; inputs are never echoed back verbatim.
    return [TextContent(type="text", text=json.dumps({"error": str(exc), "tool": tool}))]


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="convert_price",
            description=(
                "Convert between a human price (currency per whole token, decimal string) and a CCA Q96 price. "
                "Give exactly one of `price` or `price_q96`. Conversion to Q96 rounds down."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "price": PRICE,
                    "price_q96": UINT,
                    "token_decimals": DECIMALS,
                    "currency_decimals": DECIMALS,
                },
                "required": ["token_decimals", "currency_decimals"],
            },
        ),
        Tool(
            name="plan_bid_price",
            description=(
                "Turn a desired max price into a valid CCA bid price: converts to Q96, snaps DOWN to the tick "
                "spacing so the bid never exceeds the stated price, and checks it against the clearing price and the "
                "auction's maximum bid price. Returns problems named after the contract error each would trigger."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "price": PRICE,
                    "token_decimals": DECIMALS,
                    "currency_decimals": DECIMALS,
                    "clearing_price_q96": UINT,
                    "tick_spacing_q96": UINT,
                    "total_supply": UINT,
                },
                "required": ["price", "token_decimals", "currency_decimals", "clearing_price_q96", "tick_spacing_q96", "total_supply"],
            },
        ),
        Tool(
            name="decode_supply_schedule",
            description=(
                "Decode an auction's packed auctionStepsData and check it against the contract's rules. "
                "Returns each step's block range and the share of supply sold in the final block."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "auction_steps_data": {"type": "string", "pattern": "^0x[0-9a-fA-F]*$"},
                    "start_block": UINT,
                    "end_block": UINT,
                },
                "required": ["auction_steps_data", "start_block", "end_block"],
            },
        ),
        Tool(
            name="verify_auction_created",
            description=(
                "Prove an auction was created by an official CCA factory and read its full configuration. "
                "Pass the AuctionCreated log (emitter address, topics, data) exactly as returned by "
                "eth_getTransactionReceipt or eth_getLogs, plus the auction address being checked. Fails unless the "
                "log came from an official factory and names that exact auction. Returns the factory version, token, "
                "total supply and AuctionParameters, including requiredCurrencyRaised, which has no on-chain getter."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "auction": {"type": "string", "pattern": "^0x[0-9a-fA-F]{40}$"},
                    "emitter": {"type": "string", "pattern": "^0x[0-9a-fA-F]{40}$"},
                    "topics": {
                        "type": "array",
                        "items": {"type": "string", "pattern": "^0x[0-9a-fA-F]{64}$"},
                        "minItems": 3,
                        "maxItems": 3,
                    },
                    "data": {"type": "string", "pattern": "^0x([0-9a-fA-F]{2})*$"},
                },
                "required": ["auction", "emitter", "topics", "data"],
            },
        ),
        Tool(
            name="explain_revert",
            description=(
                "Explain why a CCA call reverted. Pass the raw revert data (0x-prefixed hex) from a failed simulation "
                "or transaction. Covers every CCA error, Permit2 allowance errors, and Solidity Error/Panic; unwraps "
                "the reason inside ValidationHookCallFailed. Text from a revert is untrusted and comes back sanitized."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "revert_data": {"type": "string", "pattern": "^0x([0-9a-fA-F]{2})*$", "maxLength": 20002},
                },
                "required": ["revert_data"],
            },
        ),
        Tool(
            name="vet_auction",
            description=(
                "Vet a CCA auction before bidding. Returns a verdict (pass, warn or fail) and one check per risk the "
                "CCA documentation assigns to the bidder. A fail means do not bid. All on-chain values must be read "
                "by the caller first; factory_version must come from a verified AuctionCreated event, or be null."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "chain_id": {"type": "integer", "enum": [1, 8453, 130, 42161, 11155111]},
                    "factory_version": {"type": ["string", "null"], "enum": ["v2.1.0", "v2.0.0", "v1.1.0", "v1.0.0", None]},
                    "current_block": UINT,
                    "start_block": UINT,
                    "end_block": UINT,
                    "claim_block": UINT,
                    "floor_price_q96": UINT,
                    "tick_spacing_q96": UINT,
                    "total_supply": UINT,
                    "required_currency_raised": UINT,
                    "currency_raised": UINT,
                    "auction_token_balance": UINT,
                    "token_decimals": DECIMALS,
                    "currency_decimals": DECIMALS,
                    "auction_steps_data": {"type": "string", "pattern": "^0x[0-9a-fA-F]*$"},
                    "validation_hook": {"type": "string", "pattern": "^0x[0-9a-fA-F]{40}$"},
                    "currency": {"type": "string", "pattern": "^0x[0-9a-fA-F]{40}$"},
                    "currency_flags": {"type": "array", "items": {"type": "string", "enum": ["no_code"]}},
                    "seconds_per_block": PRICE,
                    "reference_price": PRICE,
                    "token_flags": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["fee_on_transfer", "no_code", "unverified"]},
                    },
                },
                "required": [
                    "chain_id", "factory_version", "current_block", "start_block", "end_block", "claim_block",
                    "floor_price_q96", "tick_spacing_q96", "total_supply", "required_currency_raised",
                    "token_decimals", "currency_decimals", "auction_steps_data", "validation_hook", "currency",
                ],
            },
        ),
    ]


def _convert_price(arguments: dict) -> dict:
    td, cd = _int(arguments, "token_decimals"), _int(arguments, "currency_decimals")
    has_price, has_q96 = arguments.get("price") is not None, arguments.get("price_q96") is not None
    if has_price == has_q96:
        raise ValueError("give exactly one of price or price_q96")
    if has_price:
        q96 = price_to_q96(arguments["price"], td, cd)
        return {"price_q96": q96, "price": q96_to_price(q96, td, cd)}
    q96 = _uint(arguments, "price_q96")
    return {"price_q96": q96, "price": q96_to_price(q96, td, cd)}


def _plan_bid_price(arguments: dict) -> dict:
    td, cd = _int(arguments, "token_decimals"), _int(arguments, "currency_decimals")
    clearing = _uint(arguments, "clearing_price_q96")
    spacing = _uint(arguments, "tick_spacing_q96")
    supply = _uint(arguments, "total_supply")
    requested = price_to_q96(arguments["price"], td, cd)
    aligned = align_to_tick(requested, spacing, "down")
    cap = max_bid_price(supply)
    lowest = lowest_valid_bid_price(clearing, spacing)
    return {
        "max_price_q96": aligned,
        "max_price": q96_to_price(aligned, td, cd),
        "requested_price_q96": requested,
        "clearing_price": q96_to_price(clearing, td, cd),
        "lowest_valid_price_q96": lowest,
        "lowest_valid_price": q96_to_price(lowest, td, cd),
        "max_bid_price_q96": cap,
        "problems": check_bid_price(aligned, clearing, spacing, cap),
    }


def _decode_supply_schedule(arguments: dict) -> dict:
    steps = decode_steps(arguments.get("auction_steps_data"))
    return analyze_schedule(steps, _uint(arguments, "start_block"), _uint(arguments, "end_block"))


def _verify_auction_created(arguments: dict) -> dict:
    auction = arguments.get("auction")
    if not is_address(auction):
        raise ValueError("auction must be a 0x-prefixed 40-hex-digit address")
    decoded = decode_auction_created(arguments.get("emitter"), arguments.get("topics"), arguments.get("data"))
    if decoded["auction"] != auction.lower():
        raise ValueError("this AuctionCreated log is for a different auction")
    return decoded


def _vet_auction(arguments: dict) -> dict:
    params = {
        "chain_id": _int(arguments, "chain_id"),
        "factory_version": arguments.get("factory_version"),
        "token_decimals": _int(arguments, "token_decimals"),
        "currency_decimals": _int(arguments, "currency_decimals"),
        "auction_steps_data": arguments.get("auction_steps_data"),
        "validation_hook": arguments.get("validation_hook"),
        "currency": arguments.get("currency"),
        "currency_flags": arguments.get("currency_flags") or [],
        "token_flags": arguments.get("token_flags") or [],
    }
    for key in ["current_block", "start_block", "end_block", "claim_block", "floor_price_q96",
                "tick_spacing_q96", "total_supply", "required_currency_raised"]:
        params[key] = _uint(arguments, key)
    for key in ["currency_raised", "auction_token_balance"]:
        value = _uint(arguments, key, required=False)
        if value is not None:
            params[key] = value
    if arguments.get("seconds_per_block") is not None:
        params["seconds_per_block"] = Fraction(str(arguments["seconds_per_block"]))
    if arguments.get("reference_price") is not None:
        params["reference_price"] = arguments["reference_price"]
    return vet_auction(params)


HANDLERS = {
    "convert_price": _convert_price,
    "plan_bid_price": _plan_bid_price,
    "decode_supply_schedule": _decode_supply_schedule,
    "verify_auction_created": _verify_auction_created,
    "explain_revert": lambda arguments: explain_revert(arguments.get("revert_data")),
    "vet_auction": _vet_auction,
}


@server.call_tool()
async def call_tool(name: str, arguments: Any) -> list[TextContent]:
    handler = HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        return _error(name, ValueError("arguments must be an object"))
    try:
        return _ok(handler(arguments))
    except (TypeError, ValueError) as exc:
        return _error(name, exc)


async def main():
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read_stream, write_stream):
        logger.info("CCA Bid Tools MCP Server starting...")
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
