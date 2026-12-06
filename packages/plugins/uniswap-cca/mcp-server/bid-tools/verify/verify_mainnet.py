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
  bid     Drive the MCP server through a live auction's bid: prove provenance
          from the factory's AuctionCreated log, plan a price a few ticks above
          the clearing price, fund a placeholder bidder on a fork, send every
          build_bid step, read the stored bid back, and run monitor_bids. For an
          ERC-20 currency it also bids again on an existing Permit2 approval
          (only submitBid) and after warping time until that approval has under
          10 minutes left (Permit2 approve, then submitBid).

Nothing reaches a real chain: live reads are eth_call, and every transaction
goes to the local fork from an unlocked placeholder sender.

Requires: anvil (Foundry) on PATH; for `rescue` and `bid`, the `mcp` package
(bid-tools/requirements.txt). Free public RPCs are used by default; pass --rpc
for another. Exit status is 1 if any plan, simulation or fork step fails.

  python3 verify/verify_mainnet.py exits --chain ethereum --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
  python3 verify/verify_mainnet.py rescue --chain ethereum --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
  python3 verify/verify_mainnet.py bid --chain base --auction 0x321822f6ac1f82586b79a24755302e6dcf9c5fcc
"""

import argparse
import asyncio
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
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
    "unichain": "https://mainnet.unichain.org",
    "arbitrum": "https://arb1.arbitrum.io/rpc",
    "sepolia": "https://ethereum-sepolia-rpc.publicnode.com",
}
PLACEHOLDER = "0x000000000000000000000000000000000000dEaD"
ARBSYS = "0x0000000000000000000000000000000000000064"
ARBSYS_STUB = "0x4360005260206000f3"  # NUMBER PUSH1 0 MSTORE PUSH1 32 PUSH1 0 RETURN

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
            stdout=subprocess.DEVNULL, stderr=(log := tempfile.TemporaryFile()))
        self.rpc = Rpc(f"http://127.0.0.1:{port}")
        # Probe the port directly: Rpc retries a refused connection for over a minute,
        # so polling through it waited about an hour on an anvil that had already
        # exited (seen when a load-balanced RPC answered "block not found" for its head).
        for _ in range(60):
            if self.proc.poll() is not None:
                log.seek(0)
                raise RuntimeError(f"anvil exited: {log.read().decode(errors='replace').strip()[-500:]}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                self.rpc.result("eth_blockNumber", [])
                break
            except (OSError, RuntimeError):
                time.sleep(1)
        else:
            self.close()
            raise RuntimeError("anvil did not start")
        self.rpc.result("anvil_setBalance", [PLACEHOLDER, hex(10**21)])
        if int(self.rpc.result("eth_chainId", []), 16) == 42161:
            # On Arbitrum, CCA reads its block number from ArbSys(0x64).arbBlockNumber(),
            # a precompile anvil lacks: every checkpoint, exit and claim reverts on the
            # fork. Stand in code that returns NUMBER, which anvil sets to the L2 number
            # in the blocks it mines; mine one so later calls see it too.
            self.rpc.result("anvil_setCode", [ARBSYS, ARBSYS_STUB])
            self.rpc.result("evm_mine", [])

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


# --- bid (through the MCP server, on a fork) -------------------------------------------

from fractions import Fraction  # noqa: E402

from logic import AUCTION_CREATED_TOPIC, FACTORIES, PERMIT2, format_decimal, measure_block_time  # noqa: E402
from txbuilder import encode_call  # noqa: E402

BIDDER = "0x00000000000000000000000000000000000b1dde"  # placeholders; funded on the fork only
WHALE = "0x00000000000000000000000000000000000b1dd2"
BLOCKSCOUT = {"ethereum": "https://eth.blockscout.com"}
LOG_WINDOW = {"ethereum": 10_000, "base": 50_000, "unichain": 1_000, "arbitrum": 50_000}
# Selectors checked with `cast sig`.
BID_SEL = {
    "floorPrice": "0x9363c812",
    "tickSpacing": "0xd0c93a7c",
    "startBlock": "0x48cd4cb1",
    "totalSupply": "0x18160ddd",
    "validationHook": "0x8134f027",
    "nextActiveTickPrice": "0x60d3ded7",
    "currencyRaised": "0x998ba4fc",
    "decimals": "0x313ce567",
    "allowance": "0xdd62ed3e",  # ERC-20 allowance(owner, spender)
    "permit2Allowance": "0x927da105",  # Permit2 allowance(owner, token, spender)
}
SUBMIT_BID = "submitBid(uint256,uint128,address,uint256,bytes)"
ERC20_APPROVE = "approve(address,uint256)"
PERMIT2_APPROVE = "approve(address,address,uint160,uint48)"


def _aw(address: str) -> str:
    return u256(int(address, 16))


def _address(rpc: Rpc, to: str, data: str) -> str:
    return "0x" + rpc.call(to, data)[0][-40:].lower()


def find_auction_created(rpc: Rpc, chain: str, auction: str, window: int, max_windows: int):
    """Candidate AuctionCreated logs naming `auction`: from the creation transaction Blockscout reports (the
    receipt itself comes from the RPC), else eth_getLogs over official factories, walking back from the head."""
    topic1 = "0x" + _aw(auction)
    if chain in BLOCKSCOUT:
        try:
            req = urllib.request.Request(f"{BLOCKSCOUT[chain]}/api/v2/addresses/{auction}",
                                         headers={"user-agent": "curl/8"})
            info = json.load(urllib.request.urlopen(req, timeout=60))
            tx = info.get("creation_transaction_hash") or info.get("creation_tx_hash")
            receipt = rpc.result("eth_getTransactionReceipt", [tx])
            logs = [log for log in receipt["logs"]
                    if [t.lower() for t in log["topics"][:2]] == [AUCTION_CREATED_TOPIC, topic1]]
            if logs:
                return logs, f"its creation transaction {tx} (hash from Blockscout, receipt from the RPC)"
        except Exception as exc:  # fall back to logs
            print(f"Blockscout lookup failed ({exc}); searching logs instead")
    hi = rpc.block()
    for _ in range(max_windows):
        lo = max(0, hi - window + 1)
        logs = rpc.result("eth_getLogs", [{"address": list(FACTORIES), "fromBlock": hex(lo), "toBlock": hex(hi),
                                           "topics": [AUCTION_CREATED_TOPIC, topic1]}])
        if logs:
            return logs, f"eth_getLogs over official factories, blocks {lo}-{hi}"
        if lo == 0:
            break
        hi = lo - 1
    raise RuntimeError(f"no AuctionCreated log from an official factory in the last {max_windows} windows")


def fork_send_as(fork: Fork, sender: str, step: dict) -> dict:
    tx = fork.rpc.result("eth_sendTransaction", [{"from": sender, "to": step["to"], "data": step["data"],
                                                  "value": hex(int(step["value"])), "gas": hex(8_000_000)}])
    for _ in range(240):
        receipt = fork.rpc.result("eth_getTransactionReceipt", [tx])
        if receipt:
            return receipt
        time.sleep(0.5)
    raise RuntimeError("no receipt from the fork after 120 s")


def fork_simulate_as(fork: Fork, sender: str, step: dict):
    """eth_call one step on the fork; None if it succeeds, else the revert data."""
    reply = fork.rpc.request("eth_call", [{"from": sender, "to": step["to"], "data": step["data"],
                                           "value": hex(int(step["value"]))}, "latest"])
    return (reply["error"].get("data") or "0x") if "error" in reply else None


def fund_bidder(fork: Fork, currency: str, native: bool, amount: int, who: str = BIDDER) -> str:
    """Gas money always; for an ERC-20, find the balances mapping slot and write the balance."""
    fork.rpc.result("anvil_setBalance", [who, hex(10**21)])
    if native:
        return "anvil_setBalance"
    holder = _aw(who)
    for slot in range(64):
        for key in (holder + u256(slot), u256(slot) + holder):  # Solidity, then Vyper mapping layout
            loc = fork.rpc.result("web3_sha3", ["0x" + key])
            old = fork.rpc.result("eth_getStorageAt", [currency, loc, "latest"])
            fork.rpc.result("anvil_setStorageAt", [currency, loc, "0x" + u256(amount)])
            if fork.rpc.word(currency, SEL["balanceOf"] + holder) == amount:
                return f"anvil_setStorageAt on the balances mapping at slot {slot}"
            fork.rpc.result("anvil_setStorageAt", [currency, loc, "0x" + u256(int(old, 16))])
    raise RuntimeError("balance slot not found: fund the bidder by impersonating a holder instead")


def simulated_clearing_price(fork: Fork, auction: str) -> int:
    reply = fork.rpc.request("eth_call", [{"from": BIDDER, "to": auction, "data": SEL["checkpoint"]}, "latest"])
    if "error" in reply:
        raise RuntimeError(f"checkpoint() simulation reverted: {reply['error']}")
    return words(reply["result"])[0]


def bidder_reads(fork: Fork, ctx: dict, who: str = BIDDER) -> dict:
    """What Step 10 of the skill reads before build_bid, read on the fork."""
    r, auction, currency = fork.rpc, ctx["auction"], ctx["currency"]
    head = r.result("eth_getBlockByNumber", ["latest", False])
    out = {"clearing": simulated_clearing_price(fork, auction),
           "next_active": r.word(auction, BID_SEL["nextActiveTickPrice"]),
           "timestamp": int(head["timestamp"], 16)}
    if ctx["native"]:
        out["balance"] = int(r.result("eth_getBalance", [who, "latest"]), 16)
    else:
        out["balance"] = r.word(currency, SEL["balanceOf"] + _aw(who))
        out["erc20_allowance"] = r.word(currency, BID_SEL["allowance"] + _aw(who) + _aw(PERMIT2))
        w = words(r.call(PERMIT2, BID_SEL["permit2Allowance"] + _aw(who) + _aw(currency) + _aw(auction))[0])
        out["permit2_amount"], out["permit2_expiration"] = w[0], w[1]
    return out


def auction_balance(fork: Fork, ctx: dict) -> int:
    if ctx["native"]:
        return int(fork.rpc.result("eth_getBalance", [ctx["auction"], "latest"]), 16)
    return fork.rpc.word(ctx["currency"], SEL["balanceOf"] + _aw(ctx["auction"]))


async def place_bid(tool, fork: Fork, ctx: dict, label: str, ticks: int, expect: list,
                    sender: str = BIDDER, amount: int = None) -> dict:
    """Plan, build, simulate and send one bid on the fork, then read it back from storage.
    Returns {"failures", "bid_id" (or None), "rejected" (validation hook)}."""
    auction, spacing = ctx["auction"], ctx["tick_spacing"]
    td, cd = ctx["token_decimals"], ctx["currency_decimals"]
    amount = amount or ctx["amount"]
    s = bidder_reads(fork, ctx, sender)
    target = s["clearing"] + ticks * spacing + spacing // 2  # between ticks, so plan_bid_price must snap down
    human = (await tool("convert_price", {"price_q96": str(target), "token_decimals": td,
                                          "currency_decimals": cd}))["price"]
    plan = await tool("plan_bid_price", {"price": human, "token_decimals": td, "currency_decimals": cd,
                                         "clearing_price_q96": str(s["clearing"]), "tick_spacing_q96": str(spacing),
                                         "total_supply": str(ctx["total_supply"])})
    max_price = int(plan["max_price_q96"])
    head = f"  [{label}]"
    if plan["problems"] or max_price != target - target % spacing:
        print(f"{head} plan_bid_price FAILED: {max_price} for target {target}, problems {plan['problems']}")
        return {"failures": 1, "bid_id": None, "rejected": None}
    arguments = {"auction": auction, "currency": ctx["currency"], "sender": sender, "owner": sender,
                 "amount": str(amount), "currency_decimals": cd, "sender_balance": str(s["balance"]),
                 "max_price_q96": str(max_price), "floor_price_q96": str(ctx["floor_price"]),
                 "next_active_tick_price_q96": str(s["next_active"])}
    if not ctx["native"]:
        arguments.update({"erc20_allowance_to_permit2": str(s["erc20_allowance"]),
                          "permit2_amount": str(s["permit2_amount"]),
                          "permit2_expiration": str(s["permit2_expiration"]),
                          "current_timestamp": str(s["timestamp"])})
    built = await tool("build_bid", arguments)
    sigs = [step["signature"] for step in built["steps"]]
    hint = built["steps"][-1]["args"][3]
    print(f"{head} max price {plan['max_price']} ({max_price}, {ticks} ticks above clearing {s['clearing']}), "
          f"amount {built['amount']}, prevTickPrice hint {hint}")
    if ctx["native"]:
        print(f"{head} balance {s['balance']}")
    else:
        left = s["permit2_expiration"] - s["timestamp"]
        print(f"{head} balance {s['balance']}, ERC-20 allowance to Permit2 {s['erc20_allowance']}, Permit2 "
              f"allowance {s['permit2_amount']}, " + (f"expiring in {left} s" if left > 0 else "expired or unset"))
    failures = 0
    if sigs != expect:
        print(f"{head} steps {sigs}, expected {expect}  FAILED")
        failures += 1
    if Fraction(built["amount"]) != Fraction(amount, 10 ** cd):
        print(f"{head} build_bid reports amount {built['amount']} for {amount} base units  FAILED")
        failures += 1
    paid_before = auction_balance(fork, ctx)
    for step in built["steps"]:
        name = step["signature"].split("(")[0] + ("" if step["to"].lower() != PERMIT2.lower() else " (Permit2)")
        err = fork_simulate_as(fork, sender, step)
        if err is not None:
            why = explain_revert(err)
            if step["signature"] == SUBMIT_BID and int(ctx["validation_hook"], 16):
                print(f"{head} {name} rejected; the auction has validation hook {ctx['validation_hook']}: "
                      f"{why['error']} ({why['meaning']})")
                return {"failures": failures, "bid_id": None, "rejected": why}
            print(f"{head} {name} simulation REVERTED: {why['error']} ({why['meaning']})  FAILED")
            return {"failures": failures + 1, "bid_id": None, "rejected": None}
        receipt = fork_send_as(fork, sender, step)
        ok = receipt["status"] == "0x1"
        print(f"{head} fork: {name} {step['args'] if step['signature'] != SUBMIT_BID else ''} value {step['value']} "
              f"-> {'ok' if ok else 'FAILED'} (gas {int(receipt['gasUsed'], 16)})")
        if not ok:
            return {"failures": failures + 1, "bid_id": None, "rejected": None}
    bid_id = fork.rpc.word(auction, SEL["nextBidId"]) - 1
    w = words(fork.rpc.call(auction, SEL["bids"] + u256(bid_id))[0])
    owner = "0x" + w[4].to_bytes(20, "big").hex()
    paid = auction_balance(fork, ctx) - paid_before
    good = owner == sender and w[3] == max_price and w[5] == amount << 96 and paid == amount and w[2] == 0
    print(f"{head} stored bids({bid_id}): owner {owner}, maxPrice {w[3]}, amountQ96 {w[5]} (= amount << 96: "
          f"{w[5] == amount << 96}), startBlock {w[0]}; auction received {paid}  {'ok' if good else 'FAILED'}")
    return {"failures": failures + (0 if good else 1), "bid_id": bid_id, "rejected": None}


async def monitor_check(tool, rpc: Rpc, fork: Fork, ctx: dict, bid_ids: list, previous=None) -> tuple:
    """monitor_bids on the fork's state; each status must match the bid's max price against the clearing price,
    and every status that changed since `previous` must raise an alert. Returns (failures, snapshot)."""
    auction, r = ctx["auction"], fork.rpc
    clearing = simulated_clearing_price(fork, auction)
    head = rpc.block()
    span = 1000
    newer = int(rpc.result("eth_getBlockByNumber", [hex(head), False])["timestamp"], 16)
    older = int(rpc.result("eth_getBlockByNumber", [hex(head - span), False])["timestamp"], 16)
    spb = format_decimal(measure_block_time(newer, older, span), 8)
    bids, expected = [], {}
    for bid_id in bid_ids:
        w = words(r.call(auction, SEL["bids"] + u256(bid_id))[0])
        bids.append({"bid_id": str(bid_id), "max_price": str(w[3]), "exited_block": str(w[2]),
                     "tokens_filled": str(w[6])})
        expected[str(bid_id)] = ("in_the_money" if w[3] > clearing else
                                 "at_clearing_price" if w[3] == clearing else "outbid")
    report = await tool("monitor_bids", {
        "auction": {"current_block": str(r.block()), "start_block": str(ctx["start_block"]),
                    "end_block": str(ctx["end_block"]), "claim_block": str(ctx["claim_block"]),
                    "clearing_price": str(clearing), "currency_raised": str(r.word(auction, BID_SEL["currencyRaised"])),
                    "required_currency_raised": str(ctx["required_currency_raised"]),
                    "graduated": bool(r.word(auction, SEL["isGraduated"])), "seconds_per_block": spb,
                    "token_decimals": ctx["token_decimals"], "currency_decimals": ctx["currency_decimals"]},
        "bids": bids,
        **({"previous": previous} if previous else {}),
    })
    g = report["graduation"]
    print(f"  monitor_bids: phase {report['phase']}, clearing {report['clearing_price']['human']}, graduation "
          f"{g['progress_percent']}%, ends in {report['time']['to_end']['human']}, next check in "
          f"{report['next_check_seconds']} s ({spb} s per block)")
    failures = 0 if report["phase"] == "live" else 1
    alerted = {a.get("bid_id") for a in report["alerts"] if a["kind"] == "bid_status"}
    for b in report["bids"]:
        want = expected[b["bid_id"]]
        changed = bool(previous) and previous["bids"].get(b["bid_id"]) not in (None, want)
        ok = (b["status"] == want and b["action"] == ("plan_exit" if want == "outbid" else "none")
              and changed == (b["bid_id"] in alerted))
        failures += 0 if ok else 1
        print(f"    bid {b['bid_id']}: {b['status']} / action {b['action']} (expected {want})"
              f"{' / alert raised' if b['bid_id'] in alerted else ''}{'' if ok else '  FAILED'}")
    return failures, report["snapshot"]


async def bid_auction(tool, rpc: Rpc, fork: Fork, args, auction: str) -> int:
    print(f"\n{auction}")
    # 1. Provenance: the factory's own AuctionCreated log, verified by the server.
    logs, where = find_auction_created(rpc, args.chain, auction, args.log_window, args.max_windows)
    created, log = None, None
    for log in logs:
        try:
            created = await tool("verify_auction_created", {"auction": auction, "emitter": log["address"],
                                                            "topics": log["topics"], "data": log["data"]})
            break
        except RuntimeError as exc:
            print(f"  rejected a candidate log: {exc}")
    if created is None:
        print("  provenance FAILED: no log verifies")
        return 1
    p = created["parameters"]
    print(f"  provenance: AuctionCreated from the {created['factory_version']} factory {log['address']} at block "
          f"{int(log['blockNumber'], 16)}, found in {where}")
    expected = {"currency": p["currency"], "token": created["token"], "floorPrice": int(p["floorPrice"]),
                "tickSpacing": int(p["tickSpacing"]), "startBlock": int(p["startBlock"]),
                "endBlock": int(p["endBlock"]), "claimBlock": int(p["claimBlock"]),
                "totalSupply": int(created["total_supply"]), "validationHook": p["validationHook"]}
    onchain = {k: (_address(rpc, auction, {**SEL, **BID_SEL}[k]) if isinstance(v, str)
                   else rpc.word(auction, {**SEL, **BID_SEL}[k])) for k, v in expected.items()}
    differ = [k for k in expected if onchain[k] != expected[k]]
    if differ:
        print(f"  provenance FAILED: getters differ from the creation log: {differ}")
        return 1
    print(f"  getters match the log: currency {p['currency']}, floor {p['floorPrice']}, tick spacing "
          f"{p['tickSpacing']}, blocks {p['startBlock']}-{p['endBlock']} (claim {p['claimBlock']}), validation hook "
          f"{p['validationHook']}, required raise {p['requiredCurrencyRaised']}")

    # 2. Live state.
    native = int(p["currency"], 16) == 0
    current = rpc.block()
    if not int(p["startBlock"]) <= current < int(p["endBlock"]):
        print(f"  not live at block {current}: nothing to bid on")
        return 0
    cd = 18 if native else rpc.word(p["currency"], BID_SEL["decimals"])
    td = rpc.word(created["token"], BID_SEL["decimals"])
    human = args.amount or ("0.01" if native else "10")
    raw = Fraction(human) * 10 ** cd
    if raw.denominator != 1 or raw <= 0:
        print(f"  --amount {human} is not a whole number of base units")
        return 1
    ctx = {"auction": auction, "currency": p["currency"], "native": native, "token_decimals": td,
           "currency_decimals": cd, "amount": int(raw),
           "tick_spacing": int(p["tickSpacing"]), "floor_price": int(p["floorPrice"]),
           "total_supply": int(created["total_supply"]), "validation_hook": p["validationHook"],
           "start_block": int(p["startBlock"]), "end_block": int(p["endBlock"]), "claim_block": int(p["claimBlock"]),
           "required_currency_raised": int(p["requiredCurrencyRaised"])}
    print(f"  live at block {current}: {rpc.word(auction, SEL['nextBidId'])} bid(s), clearing price "
          f"{rpc.word(auction, SEL['checkpoint'])} (simulated checkpoint()), "
          f"nextActiveTickPrice {rpc.word(auction, BID_SEL['nextActiveTickPrice'])}, currencyRaised "
          f"{rpc.word(auction, BID_SEL['currencyRaised'])}; token decimals {td}, currency decimals {cd}")

    # 3. Fund the bidder on the fork.
    how = fund_bidder(fork, p["currency"], native, ctx["amount"] * 10)
    print(f"  funded bidder {BIDDER} on the fork with {'native currency' if native else 'the currency'} ({how})")

    # 4-6. Bid, send, read back.
    failures, results = 0, []
    if native:
        results.append(await place_bid(tool, fork, ctx, "native", args.ticks, [SUBMIT_BID]))
        # One tick above the clearing price: below the tick just made (or onto an existing one).
        results.append(await place_bid(tool, fork, ctx, "native low", 1, [SUBMIT_BID]))
    else:
        results.append(await place_bid(tool, fork, ctx, "erc20 fresh", args.ticks,
                                       [ERC20_APPROVE, PERMIT2_APPROVE, SUBMIT_BID]))
        # An approval the bidder already holds: unlimited to Permit2, twice the amount through Permit2, 1 hour.
        now = int(fork.rpc.result("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        for sig, call_args, to in [(ERC20_APPROVE, [PERMIT2, (1 << 256) - 1], p["currency"]),
                                   (PERMIT2_APPROVE, [p["currency"], auction, 2 * ctx["amount"], now + 3600], PERMIT2)]:
            fork_send_as(fork, BIDDER, {"to": to, "data": encode_call(sig, call_args), "value": 0})
        print("  set up an existing approval: unlimited ERC-20 allowance to Permit2, Permit2 allowance of twice "
              "the amount for 1 hour")
        results.append(await place_bid(tool, fork, ctx, "erc20 reuse", args.ticks + 2, [SUBMIT_BID]))
        s = bidder_reads(fork, ctx)
        warp = s["permit2_expiration"] - s["timestamp"] - 300
        fork.rpc.result("evm_increaseTime", [warp])
        fork.rpc.result("evm_mine", [])
        print(f"  warped {warp} s: the Permit2 approval now has about 300 s left")
        results.append(await place_bid(tool, fork, ctx, "erc20 renew", args.ticks + 4, [PERMIT2_APPROVE, SUBMIT_BID]))
        # A non-zero ERC-20 allowance below the amount: reset to zero first (USDT-style tokens require it).
        fork_send_as(fork, BIDDER, {"to": p["currency"], "value": 0,
                                    "data": encode_call(ERC20_APPROVE, [PERMIT2, ctx["amount"] // 2])})
        print("  set the ERC-20 allowance to Permit2 to half the amount")
        results.append(await place_bid(tool, fork, ctx, "erc20 reset", args.ticks + 6,
                                       [ERC20_APPROVE, ERC20_APPROVE, PERMIT2_APPROVE, SUBMIT_BID]))
    failures += sum(r_["failures"] for r_ in results)
    for r_ in results:
        if r_["rejected"]:
            print(f"  validation hook rejection: {r_['rejected']['error']}")

    # 7. Monitor.
    bid_ids = [r_["bid_id"] for r_ in results if r_["bid_id"] is not None]
    if not bid_ids:
        return failures
    bad, snapshot = await monitor_check(tool, rpc, fork, ctx, bid_ids)
    failures += bad

    # 8. Outbid: a second placeholder bids three times the supply's worth at a tick far above, so the clearing
    # price passes every bid above; then monitor again, and bid once more on the moved clearing price.
    whale_ticks = args.ticks + 20
    est = simulated_clearing_price(fork, auction) + whale_ticks * ctx["tick_spacing"]
    whale_amount = 3 * ctx["total_supply"] * est // (1 << 96)
    fund_bidder(fork, p["currency"], native, whale_amount, WHALE)
    whale = await place_bid(tool, fork, ctx, "outbidder", whale_ticks,
                            [SUBMIT_BID] if native else [ERC20_APPROVE, PERMIT2_APPROVE, SUBMIT_BID],
                            sender=WHALE, amount=whale_amount)
    failures += whale["failures"]
    if whale["bid_id"] is None:
        return failures
    fork.rpc.result("evm_mine", [])
    bad, snapshot = await monitor_check(tool, rpc, fork, ctx, bid_ids, snapshot)
    failures += bad
    again = await place_bid(tool, fork, ctx, "after outbid", args.ticks,
                            [SUBMIT_BID] if native else [ERC20_APPROVE, PERMIT2_APPROVE, SUBMIT_BID])
    failures += again["failures"]
    if again["bid_id"] is not None:
        bad, _ = await monitor_check(tool, rpc, fork, ctx, bid_ids + [again["bid_id"]], snapshot)
        failures += bad
    return failures


async def run_bid(args) -> int:
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        print("bid mode needs the mcp package: pip3 install -r requirements.txt")
        return 1

    rpc = Rpc(args.rpc)
    fork = Fork(args.rpc)
    params = StdioServerParameters(command=sys.executable, args=["-u", "server.py"], cwd=TOOLS,
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
    failures = 0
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

                for auction in args.auction:
                    failures += await bid_auction(tool, rpc, fork, args, auction)
    finally:
        fork.close()
    print(f"\n{'FAILED' if failures else 'OK'}: {failures} failure(s)")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=["exits", "rescue", "bid"])
    parser.add_argument("--chain", choices=sorted(RPCS), default="ethereum")
    parser.add_argument("--auction", action="append", required=True, help="auction address (repeat for exits)")
    parser.add_argument("--owner", help="rescue: bid owner (default: the owner with the most open bids)")
    parser.add_argument("--max-bids", type=int, default=8, help="exits: unexited bids to sample per auction")
    parser.add_argument("--rpc", help="RPC URL (default: a free public RPC for the chain)")
    parser.add_argument("--amount", help="bid: amount per bid in human currency units (default 0.01 native, 10 ERC-20)")
    parser.add_argument("--ticks", type=int, default=3, help="bid: ticks above the clearing price for the first bid")
    parser.add_argument("--log-window", type=int, help="bid: blocks per eth_getLogs query (default per chain)")
    parser.add_argument("--max-windows", type=int, default=400, help="bid: eth_getLogs windows to search back")
    args = parser.parse_args()
    args.log_window = args.log_window or LOG_WINDOW.get(args.chain, 10_000)
    args.rpc = args.rpc or RPCS[args.chain]
    for a in args.auction + ([args.owner] if args.owner else []):
        if not is_address(a):
            parser.error(f"not an address: {a}")
    args.auction = [a.lower() for a in args.auction]
    if args.mode == "rescue" and len(args.auction) != 1:
        parser.error("rescue takes exactly one --auction")
    if args.mode == "bid":
        if args.ticks < 1:
            parser.error("--ticks must be at least 1: a bid must be above the clearing price")
        return asyncio.run(run_bid(args))
    return run_exits(args) if args.mode == "exits" else asyncio.run(run_rescue(args))


if __name__ == "__main__":
    sys.exit(main())
