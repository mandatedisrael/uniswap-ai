#!/usr/bin/env python3
"""
Check cca-bid-tools against real auctions. Opt-in: makes network calls and
starts a local anvil fork. Not part of the MCP server and not run in CI.

  exits   Plan every sampled unexited bid with plan_exit, build it with
          txbuilder, and simulate it with eth_call on live state. Then, on a
          fork, send one exit, plan again, and send the claim it returns.
  rescue  Drive the MCP server like an agent: scan the bids (Multicall3), pick
          an owner, plan_rescue, run every step on a fork, and compare what the
          auction's events say it released with what the owner received.

Nothing reaches a real chain: live reads are eth_call, and every transaction
goes to the local fork from an unlocked placeholder sender.

Requires: anvil (Foundry) on PATH; for `rescue`, the `mcp` package
(bid-tools/requirements.txt). Free public RPCs are used by default; pass --rpc
for another. Exit status is 1 if any plan, simulation or fork step fails.

  python3 verify/verify_mainnet.py exits --chain ethereum --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
  python3 verify/verify_mainnet.py rescue --chain ethereum --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
"""

import argparse
import asyncio
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

from errors import explain_revert  # noqa: E402
from exits import plan_exit  # noqa: E402
from logic import is_address  # noqa: E402
from scan import MAX_SCAN, build_bid_scan, decode_bid_scan  # noqa: E402
from txbuilder import build_from_plan  # noqa: E402

RPCS = {
    "ethereum": "https://ethereum-rpc.publicnode.com",
    "base": "https://base-rpc.publicnode.com",
    "unichain": "https://unichain-rpc.publicnode.com",
    "arbitrum": "https://arbitrum-one-rpc.publicnode.com",
    "sepolia": "https://ethereum-sepolia-rpc.publicnode.com",
}
PLACEHOLDER = "0x000000000000000000000000000000000000dEaD"

# Selectors and event topics, each checked with `cast sig` / `cast keccak`.
SEL = {
    "endBlock": "0x083c6323",
    "claimBlock": "0x37dfbc4b",
    "nextBidId": "0xdc269049",
    "isGraduated": "0x9e5f2602",
    "lastCheckpointedBlock": "0x11ea09d0",
    "checkpoints": "0xb122db60",
    "checkpoint": "0xc2c4c5c1",
    "bids": "0x4423c5f1",
    "token": "0xfc0c546a",
    "currency": "0xe5a6b10f",
    "balanceOf": "0x70a08231",
}
BID_EXITED = "0x054fe6469466a0b4d2a6ae4b100e5f9c494c958f04b4000f44d470088dd97930"
TOKENS_CLAIMED = "0x880f2ef2613b092f1a0a819f294155c98667eb294b7e6bf7a3810278142c1a1c"


def u256(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def words(data: str) -> list:
    return [int(data[2 + 64 * i:66 + 64 * i], 16) for i in range((len(data) - 2) // 64)]


class Rpc:
    def __init__(self, url: str):
        self.url = url

    def request(self, method: str, params: list):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        for attempt in range(8):
            try:
                req = urllib.request.Request(self.url, data=body,
                                             headers={"content-type": "application/json", "user-agent": "curl/8"})
                return json.load(urllib.request.urlopen(req, timeout=120))
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 502, 503, 504):
                    raise
            except (urllib.error.URLError, http.client.HTTPException, socket.timeout, ConnectionError):
                pass
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{method} failed after retries on {self.url}")

    def result(self, method: str, params: list):
        reply = self.request(method, params)
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def call(self, to: str, data: str):
        """eth_call; returns (result, None) or (None, revert data)."""
        reply = self.request("eth_call", [{"to": to, "data": data, "from": PLACEHOLDER}, "latest"])
        if "error" in reply:
            return None, (reply["error"].get("data") or "0x")
        return reply["result"], None

    def word(self, to: str, data: str, index: int = 0) -> int:
        result, err = self.call(to, data)
        if result is None:
            raise RuntimeError(f"call to {to} reverted: {err}")
        return words(result)[index]

    def block(self) -> int:
        return int(self.result("eth_blockNumber", []), 16)


class Fork:
    """A local anvil fork; transactions come from an unlocked placeholder."""

    def __init__(self, url: str):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.proc = subprocess.Popen(
            ["anvil", "--fork-url", url, "--port", str(port), "--auto-impersonate", "--silent"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.rpc = Rpc(f"http://127.0.0.1:{port}")
        for _ in range(60):
            try:
                self.rpc.result("eth_blockNumber", [])
                break
            except Exception:
                time.sleep(1)
        else:
            self.close()
            raise RuntimeError("anvil did not start")
        self.rpc.result("anvil_setBalance", [PLACEHOLDER, hex(10**21)])

    def send(self, to: str, data: str) -> dict:
        tx = self.rpc.result("eth_sendTransaction",
                             [{"from": PLACEHOLDER, "to": to, "data": data, "gas": hex(8_000_000)}])
        for _ in range(240):
            receipt = self.rpc.result("eth_getTransactionReceipt", [tx])
            if receipt:
                return receipt
            time.sleep(0.5)
        raise RuntimeError("no receipt from the fork after 120 s")

    def close(self):
        self.proc.kill()


# --- Reads shared by both modes -------------------------------------------------------

def read_state(rpc: Rpc, auction: str) -> dict:
    return {
        "current_block": rpc.block(),
        "end_block": rpc.word(auction, SEL["endBlock"]),
        "claim_block": rpc.word(auction, SEL["claimBlock"]),
        "last_checkpointed_block": rpc.word(auction, SEL["lastCheckpointedBlock"]),
        "graduated": bool(rpc.word(auction, SEL["isGraduated"])),
    }


def scan_all(rpc: Rpc, auction: str) -> list:
    """Every bid, read with Multicall3 in windows of MAX_SCAN."""
    total = rpc.word(auction, SEL["nextBidId"])
    bids = []
    for start in range(0, total, MAX_SCAN):
        scan = build_bid_scan(auction, start, min(MAX_SCAN, total - start))
        raw, err = rpc.call(scan["to"], scan["data"])
        if raw is None:
            raise RuntimeError(f"bid scan reverted: {err}")
        bids += decode_bid_scan(raw, start)["bids"]
    return bids


def walk_checkpoints(rpc: Rpc, auction: str, last: int, open_bids: list) -> dict:
    """Walk prev from `last` until a checkpoint is below every open bid's max price."""
    if not open_bids:
        return {}
    oldest = min(int(b["start_block"]) for b in open_bids)
    lowest_max = min(int(b["max_price"]) for b in open_bids)
    cps, block = {}, last
    while block and block >= oldest:
        w = words(rpc.call(auction, SEL["checkpoints"] + u256(block))[0])
        cps[block] = {"clearing_price": w[0], "prev": w[4], "next": w[5]}
        if w[0] < lowest_max:
            break  # clearing prices never fall: everything older is lower still
        block = w[4]
    return cps


def add_final_state(fork: Fork, auction: str, state: dict) -> bool:
    """If the end block is not checkpointed, read the final state on the fork. Returns True if isGraduated changed."""
    if state["current_block"] < state["end_block"] or state["last_checkpointed_block"] == state["end_block"]:
        return False
    receipt = fork.send(auction, SEL["checkpoint"])
    if receipt["status"] != "0x1":
        raise RuntimeError("checkpoint() failed on the fork")
    state["final_graduated"] = bool(fork.rpc.word(auction, SEL["isGraduated"]))
    state["final_clearing_price"] = fork.rpc.word(auction, SEL["checkpoints"] + u256(state["end_block"]))
    return state["final_graduated"] != state["graduated"]


def released_by_events(receipt: dict, auction: str):
    """(currency refunded, tokens released) from the auction's own events in a receipt."""
    refunded = released = 0
    for log in receipt["logs"]:
        if log["address"].lower() != auction.lower():
            continue
        if log["topics"][0] == BID_EXITED:
            refunded += words(log["data"])[1]
        elif log["topics"][0] == TOKENS_CLAIMED:
            released += words(log["data"])[0]
    return refunded, released


# --- exits ----------------------------------------------------------------------------

def run_exits(args) -> int:
    rpc = Rpc(args.rpc)
    failures = 0
    fork = None
    try:
        for auction in args.auction:
            state = read_state(rpc, auction)
            bids = scan_all(rpc, auction)
            open_bids = [b for b in bids if b["exited_block"] == 0][:args.max_bids]
            print(f"\n{auction}: {len(bids)} bids, sampling {len(open_bids)} not exited; "
                  f"ended {state['current_block'] >= state['end_block']}, graduated getter {state['graduated']}")
            if not open_bids:
                continue
            fork = fork or Fork(args.rpc)
            if add_final_state(fork, auction, state):
                print(f"  isGraduated() changes to {state['final_graduated']} at the final checkpoint")
            cps = walk_checkpoints(rpc, auction, state["last_checkpointed_block"], open_bids)
            print(f"  read {len(cps)} checkpoint(s)")
            first_ok = None
            for b in open_bids:
                try:
                    plan = plan_exit(b["bid_id"], b, state, cps)
                except ValueError as exc:
                    print(f"  bid {b['bid_id']}: PLAN ERROR {exc}")
                    failures += 1
                    continue
                tx = build_from_plan(auction, plan)
                if tx is None:
                    print(f"  bid {b['bid_id']}: {plan['action']} ({plan['reason']})")
                    continue
                result, err = rpc.call(auction, tx["data"])
                if result is None:
                    failures += 1
                    print(f"  bid {b['bid_id']}: {plan['action']} {plan['args']} -> REVERT {explain_revert(err)['error']}")
                else:
                    print(f"  bid {b['bid_id']}: {plan['action']} {plan['args']} -> simulation ok")
                    if first_ok is None and plan["action"] in ("exit", "exit_partial"):
                        first_ok = (b["bid_id"], tx)
            if first_ok:
                failures += lifecycle(fork, auction, state, *first_ok)
    finally:
        if fork:
            fork.close()
    print(f"\n{'FAILED' if failures else 'OK'}: {failures} failure(s)")
    return 1 if failures else 0


def lifecycle(fork: Fork, auction: str, state: dict, bid_id: int, exit_tx: dict) -> int:
    """Send one exit on the fork, plan again from the fork's state, and send the claim."""
    receipt = fork.send(auction, exit_tx["data"])
    if receipt["status"] != "0x1":
        print(f"  lifecycle bid {bid_id}: exit FAILED on the fork")
        return 1
    w = words(fork.rpc.call(auction, SEL["bids"] + u256(bid_id))[0])
    bid = {"start_block": w[0], "exited_block": w[2], "max_price": w[3], "tokens_filled": w[6]}
    after = read_state(fork.rpc, auction)
    plan = plan_exit(bid_id, bid, after, {})
    line = f"  lifecycle bid {bid_id}: exited, tokensFilled {bid['tokens_filled']}, next {plan['action']}"
    if plan["action"] == "claim":
        receipt = fork.send(auction, build_from_plan(auction, plan)["data"])
        _, released = released_by_events(receipt, auction)
        line += f" -> claim status {receipt['status']}, released {released}"
        if receipt["status"] != "0x1" or released != bid["tokens_filled"]:
            print(line + "  FAILED")
            return 1
    print(line)
    return 0


# --- rescue (through the MCP server) ---------------------------------------------------

async def run_rescue(args) -> int:
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        print("rescue mode needs the mcp package: pip3 install -r requirements.txt")
        return 1

    rpc = Rpc(args.rpc)
    auction = args.auction[0]
    fork = Fork(args.rpc)
    params = StdioServerParameters(command=sys.executable, args=["-u", "server.py"], cwd=TOOLS,
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
    try:
        async with stdio_client(params, errlog=open(os.devnull, "w")) as (r, w):
            async with ClientSession(r, w) as session:
                await session.initialize()

                async def tool(name, arguments):
                    res = await session.call_tool(name, arguments)
                    out = json.loads(res.content[0].text)
                    if isinstance(out, dict) and out.get("error"):
                        raise RuntimeError(f"{name}: {out}")
                    return out

                # 1. Scan through the server's tools.
                total = rpc.word(auction, SEL["nextBidId"])
                bids = []
                for start in range(0, total, MAX_SCAN):
                    scan = await tool("build_bid_scan", {"auction": auction, "start_id": str(start),
                                                         "count": min(MAX_SCAN, total - start)})
                    raw, err = rpc.call(scan["to"], scan["data"])
                    if raw is None:
                        raise RuntimeError(f"bid scan reverted: {err}")
                    bids += (await tool("decode_bid_scan", {"result": raw, "start_id": str(start)}))["bids"]
                print(f"scanned {len(bids)} of {total} bids in {(total + MAX_SCAN - 1) // MAX_SCAN} call(s)")

                # 2. Owner: given, or the one with the most bids not exited.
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
                        print("no bid in this auction is waiting to be exited")
                        return 0
                    owner = max(counts, key=counts.get)
                mine = [b for b in bids if b["owner"] == owner]
                open_bids = [b for b in mine if b["exited_block"] == 0]
                print(f"owner {owner}: {len(mine)} bid(s), {len(open_bids)} not exited")
                if not mine:
                    return 1

                # 3. State, final state, checkpoints.
                state = read_state(rpc, auction)
                if add_final_state(fork, auction, state):
                    print(f"isGraduated() changes to {state['final_graduated']} at the final checkpoint")
                cps = walk_checkpoints(rpc, auction, state["last_checkpointed_block"], open_bids)
                print(f"read {len(cps)} checkpoint(s)")

                # 4. Plan through the server.
                as_str = {k: (str(v) if isinstance(v, int) and not isinstance(v, bool) else v) for k, v in state.items()}
                plan = await tool("plan_rescue", {
                    "auction_address": auction, "owner": owner, "auction": as_str,
                    "checkpoints": [{"block": str(k), **{f: str(v[f]) for f in ("clearing_price", "prev", "next")}}
                                    for k, v in cps.items()],
                    "bids": [{"bid_id": str(b["bid_id"]), "owner": b["owner"], "start_block": str(b["start_block"]),
                              "exited_block": str(b["exited_block"]), "max_price": str(b["max_price"]),
                              "tokens_filled": str(b["tokens_filled"])} for b in mine],
                })
                print(f"plan: {plan['status']} {plan['summary']}" + (f" ({plan['note']})" if plan.get("note") else ""))
                for step in plan["steps"]:
                    print(f"  {step['signature']} {step['args']}")

                # 5. Preview on the fork.
                token = "0x" + rpc.call(auction, SEL["token"])[0][-40:]
                currency = "0x" + rpc.call(auction, SEL["currency"])[0][-40:]
                native = int(currency, 16) == 0

                def balances():
                    cur = (int(fork.rpc.result("eth_getBalance", [owner, "latest"]), 16) if native
                           else fork.rpc.word(currency, SEL["balanceOf"] + u256(int(owner, 16))))
                    return cur, fork.rpc.word(token, SEL["balanceOf"] + u256(int(owner, 16)))

                before = balances()
                refunded = released = 0
                failures = 0
                for step in plan["steps"]:
                    receipt = fork.send(step["to"], step["data"])
                    ok = receipt["status"] == "0x1"
                    failures += 0 if ok else 1
                    print(f"  fork: {step['signature'].split('(')[0]} -> {'ok' if ok else 'FAILED'}")
                    r_, t_ = released_by_events(receipt, auction)
                    refunded, released = refunded + r_, released + t_
                after = balances()
                got_currency, got_token = after[0] - before[0], after[1] - before[1]
                unit = "wei" if native else f"base units of {currency}"
                print(f"auction events: refunded {refunded} {unit}, released {released} base units of {token}")
                print(f"owner balances: +{got_currency} {unit}, +{got_token} base units of {token}")
                if (got_currency, got_token) != (refunded, released):
                    print("WARNING: events and balances differ; the token or currency is not a plain ERC-20 "
                          "transfer. Read its source before telling a user what they receive.")
                print(f"\n{'FAILED' if failures else 'OK'}: {failures} failure(s)")
                return 1 if failures else 0
    finally:
        fork.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=["exits", "rescue"])
    parser.add_argument("--chain", choices=sorted(RPCS), default="ethereum")
    parser.add_argument("--auction", action="append", required=True, help="auction address (repeat for exits)")
    parser.add_argument("--owner", help="rescue: bid owner (default: the owner with the most open bids)")
    parser.add_argument("--max-bids", type=int, default=8, help="exits: unexited bids to sample per auction")
    parser.add_argument("--rpc", help="RPC URL (default: a free public RPC for the chain)")
    args = parser.parse_args()
    args.rpc = args.rpc or RPCS[args.chain]
    for a in args.auction + ([args.owner] if args.owner else []):
        if not is_address(a):
            parser.error(f"not an address: {a}")
    args.auction = [a.lower() for a in args.auction]
    if args.mode == "rescue" and len(args.auction) != 1:
        parser.error("rescue takes exactly one --auction")
    return run_exits(args) if args.mode == "exits" else asyncio.run(run_rescue(args))


if __name__ == "__main__":
    sys.exit(main())
