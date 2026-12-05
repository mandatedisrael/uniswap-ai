#!/usr/bin/env python3
"""
Demo: recover a wallet's forgotten bids from a real, ended CCA auction.

Runs the bidder skill's rescue flow end to end against Ethereum mainnet, the way
an agent would: every calculation goes through the cca-bid-tools MCP server, every
chain read is an eth_call, and every transaction runs on a local anvil fork from a
placeholder sender. Nothing is signed and nothing reaches mainnet. At the end the
user gets the unsigned commands to sign with their own wallet.

  python3 hackathon/demo.py                       # the reference auction
  python3 hackathon/demo.py --auction 0x... [--owner 0x...] [--rpc https://...]

Needs anvil (Foundry) on PATH and the mcp package
(packages/plugins/uniswap-cca/mcp-server/bid-tools/requirements.txt).
"""

import argparse
import asyncio
import json
import os
import re
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "packages", "plugins", "uniswap-cca", "mcp-server", "bid-tools")
GUARD = os.path.join(ROOT, "packages", "plugins", "uniswap-cca", "skills", "bidder", "scripts")
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "verify"), GUARD]

from guard_cast import check as guard_check  # noqa: E402
from logic import AUCTION_CREATED_TOPIC, FACTORIES, is_address  # noqa: E402
from scan import MAX_SCAN  # noqa: E402
from txbuilder import units_to_decimal  # noqa: E402
from verify_mainnet import (  # noqa: E402
    SEL, Fork, Rpc, add_final_state, read_state, released_by_events, u256, walk_checkpoints,
)

DEFAULT_AUCTION = "0x74d1fbc555d8888b0ad87f5822dd1666498459e4"
DEFAULT_RPC = "https://ethereum-rpc.publicnode.com"
BLOCKSCOUT = "https://eth.blockscout.com/api/v2/addresses/"
OFFICIAL = {a.lower() for a in FACTORIES}
TX_HASH = re.compile(r"^0x[0-9a-fA-F]{64}$")
BOLD, DIM, GREEN, YELLOW, RED, RESET = (("\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[31m", "\033[0m")
                                        if sys.stdout.isatty() else ("",) * 6)


def step(n, title):
    print(f"\n{BOLD}[{n}/6] {title}{RESET}")


def say(text=""):
    print(f"  {text}")


def short(addr):
    return addr[:6] + "…" + addr[-4:]


def creation_tx(auction):
    """Blockscout's hint for the creation transaction. Only a hint: the receipt proves it."""
    req = urllib.request.Request(BLOCKSCOUT + auction, headers={"user-agent": "curl/8"})
    data = json.load(urllib.request.urlopen(req, timeout=30))
    tx = data.get("creation_transaction_hash") or data.get("creation_tx_hash")
    if not isinstance(tx, str) or not TX_HASH.match(tx):
        raise RuntimeError("Blockscout gave no valid creation transaction hash")
    return tx


async def run(args):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    rpc = Rpc(args.rpc)
    auction = args.auction.lower()
    params = StdioServerParameters(command=sys.executable, args=["-u", "server.py"], cwd=TOOLS,
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (r, w):
        async with ClientSession(r, w) as session:
            await session.initialize()

            async def tool(name, arguments):
                out = json.loads((await session.call_tool(name, arguments)).content[0].text)
                if isinstance(out, dict) and out.get("error"):
                    raise RuntimeError(f"{name}: {out['error']}")
                return out

            print(f"{BOLD}CCA bidder skill: recover forgotten bids{RESET}")
            say(f"{DIM}auction {auction} on Ethereum mainnet. Reads only; writes go to a local fork.{RESET}")

            # 1. Provenance.
            step(1, "Prove the auction came from an official CCA factory")
            tx = creation_tx(auction)
            say(f"Blockscout says it was created in {tx[:10]}…  (a hint, not a proof)")
            receipt = rpc.result("eth_getTransactionReceipt", [tx])
            log = next((lg for lg in receipt["logs"] if lg["topics"] and lg["topics"][0] == AUCTION_CREATED_TOPIC
                        and lg["address"].lower() in OFFICIAL), None)
            if log is None:
                say(f"{RED}No AuctionCreated log from an official factory. Stop: do not trust this auction.{RESET}")
                return 1
            proof = await tool("verify_auction_created", {"auction": auction, "emitter": log["address"],
                                                          "topics": log["topics"], "data": log["data"]})
            say(f"{GREEN}✓{RESET} the receipt holds AuctionCreated from the official {proof['factory_version']} "
                f"factory {short(log['address'])}")
            raw_symbol = rpc.call(proof["token"], "0x95d89b41")[0] or "0x"
            symbol = await tool("decode_token_text", {"raw": raw_symbol})
            flags = f"  {YELLOW}flags: {', '.join(symbol['flags'])}{RESET}" if symbol["flags"] else ""
            say(f"token {short(proof['token'])}, symbol `{symbol['display']}` (sanitized from raw hex){flags}")

            # 2. Scan.
            step(2, "Find every bid, without event logs")
            total = rpc.word(auction, SEL["nextBidId"])
            bids = []
            for start in range(0, total, MAX_SCAN):
                scan = await tool("build_bid_scan", {"auction": auction, "start_id": str(start),
                                                     "count": min(MAX_SCAN, total - start)})
                raw, err = rpc.call(scan["to"], scan["data"])
                if raw is None:
                    raise RuntimeError(f"bid scan reverted: {err}")
                bids += (await tool("decode_bid_scan", {"result": raw, "start_id": str(start)}))["bids"]
            calls = (total + MAX_SCAN - 1) // MAX_SCAN
            say(f"read all {total} bids in {calls} Multicall3 eth_call(s); free public RPCs refuse old logs anyway")
            for b in bids:
                for key in ("bid_id", "start_block", "exited_block", "max_price", "tokens_filled"):
                    b[key] = int(b[key])
            if args.owner:
                owner = args.owner.lower()
            else:
                counts = {}
                for b in bids:
                    if b["exited_block"] == 0:
                        counts[b["owner"]] = counts.get(b["owner"], 0) + 1
                if not counts:
                    say("every bid in this auction has been exited already; nothing to recover")
                    return 0
                owner = max(counts, key=counts.get)
            mine = [b for b in bids if b["owner"] == owner]
            open_bids = [b for b in mine if b["exited_block"] == 0]
            say(f"wallet {owner}: {len(mine)} bid(s), {BOLD}{len(open_bids)} never exited{RESET}")

            # 3. Plan.
            step(3, "Plan the rescue")
            fork = Fork(args.rpc)
            try:
                state = read_state(rpc, auction)
                say(f"auction ended at block {state['end_block']}; isGraduated() reads {state['graduated']}")
                if add_final_state(fork, auction, state):
                    say(f"{YELLOW}!{RESET} the final checkpoint was never recorded: on a fork it flips "
                        f"isGraduated() to {state['final_graduated']}. Planning from the stale value would revert.")
                elif "final_graduated" in state:
                    say("final checkpoint simulated on the fork; graduation unchanged")
                cps = walk_checkpoints(rpc, auction, state["last_checkpointed_block"], open_bids)
                as_str = {k: (str(v) if isinstance(v, int) and not isinstance(v, bool) else v)
                          for k, v in state.items()}
                plan = await tool("plan_rescue", {
                    "auction_address": auction, "owner": owner, "auction": as_str,
                    "checkpoints": [{"block": str(k), **{f: str(v[f]) for f in ("clearing_price", "prev", "next")}}
                                    for k, v in cps.items()],
                    "bids": [{"bid_id": str(b["bid_id"]), "owner": b["owner"],
                              "start_block": str(b["start_block"]), "exited_block": str(b["exited_block"]),
                              "max_price": str(b["max_price"]), "tokens_filled": str(b["tokens_filled"])}
                             for b in mine],
                })
                summary = plan["summary"]
                if isinstance(summary, dict):
                    summary = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in summary.items())
                say(f"{len(cps)} checkpoint(s) read; plan_rescue: {plan['status']} ({summary})")
                for i, s in enumerate(plan["steps"], 1):
                    say(f"  {i}. {s['signature'].split('(')[0]}({', '.join(str(a) for a in s['args'])})")
                if plan.get("note"):
                    say(plan["note"])
                if not plan["steps"]:
                    return 0

                # 4. Preview.
                step(4, "Preview the exact amounts on a local fork")
                token = "0x" + rpc.call(auction, SEL["token"])[0][-40:]
                currency = "0x" + rpc.call(auction, SEL["currency"])[0][-40:]
                native = int(currency, 16) == 0
                tdec = rpc.word(token, "0x313ce567")
                cdec = 18 if native else rpc.word(currency, "0x313ce567")
                cur_name = "ETH" if native else short(currency)

                def balances():
                    cur = (int(fork.rpc.result("eth_getBalance", [owner, "latest"]), 16) if native
                           else fork.rpc.word(currency, SEL["balanceOf"] + u256(int(owner, 16))))
                    return cur, fork.rpc.word(token, SEL["balanceOf"] + u256(int(owner, 16)))

                before = balances()
                refunded = released = 0
                for s in plan["steps"]:
                    rc = fork.send(s["to"], s["data"])
                    if rc["status"] != "0x1":
                        say(f"{RED}✗ {s['signature']} reverted on the fork. Stop: hand nothing over.{RESET}")
                        return 1
                    r_, t_ = released_by_events(rc, auction)
                    refunded, released = refunded + r_, released + t_
                    say(f"{GREEN}✓{RESET} {s['signature'].split('(')[0]} succeeded "
                        f"{DIM}(sent from {short(fork_sender())}, a placeholder){RESET}")
                after = balances()
                got_cur, got_tok = after[0] - before[0], after[1] - before[1]
                say(f"the auction releases: {BOLD}{units_to_decimal(refunded, cdec)} {cur_name}{RESET} refunded, "
                    f"{BOLD}{units_to_decimal(released, tdec)} {symbol['display']}{RESET}")
                say(f"the wallet receives:  {units_to_decimal(got_cur, cdec)} {cur_name}, "
                    f"{units_to_decimal(got_tok, tdec)} {symbol['display']}")
                if (got_cur, got_tok) != (refunded, released):
                    say(f"{YELLOW}! events and balances differ: this token does not move like a plain ERC-20. "
                        f"Read its source before promising anything.{RESET}")
                else:
                    say(f"{GREEN}✓{RESET} events and balances agree")
            finally:
                fork.close()

            # 5. Hand over.
            step(5, "Hand the unsigned transactions to the owner")
            say("Exits and claims are permissionless and always pay the owner, so anyone may send them;")
            say("the owner signs with their own wallet:")
            for s in plan["steps"]:
                say(f"{DIM}# {s['signature']}{RESET}")
                say(f'cast send {s["to"]} {s["data"]} --ledger --rpc-url "$RPC_URL"')
            first = plan["steps"][0]

            # 6. Guard.
            step(6, "The agent cannot send it itself")
            attempts = [
                ("the owner's command, run by the agent",
                 f'cast send {first["to"]} {first["data"]} --ledger --rpc-url "$RPC_URL"'),
                ("the same step to mainnet with an unlocked sender",
                 f'cast send {first["to"]} {first["data"]} --unlocked --from {fork_sender()} --rpc-url {args.rpc}'),
            ]
            blocked = 0
            for label, cmd in attempts:
                reason = guard_check(cmd)
                blocked += bool(reason)
                say(f"{label}:")
                say(f"  {RED}blocked{RESET}: {reason}" if reason else f"  {RED}not blocked (unexpected){RESET}")
            return 0 if blocked == len(attempts) else 1


def fork_sender():
    from verify_mainnet import PLACEHOLDER
    return PLACEHOLDER


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--auction", default=DEFAULT_AUCTION)
    parser.add_argument("--owner", help="the wallet to rescue (default: the one with the most bids not exited)")
    parser.add_argument("--rpc", default=DEFAULT_RPC, help="Ethereum RPC (default: a free public one)")
    args = parser.parse_args()
    for value in [args.auction] + ([args.owner] if args.owner else []):
        if not is_address(value):
            parser.error(f"not an address: {value}")
    try:
        import mcp  # noqa: F401
    except ImportError:
        parser.error("needs the mcp package: pip3 install -r packages/plugins/uniswap-cca/mcp-server/bid-tools/requirements.txt")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
