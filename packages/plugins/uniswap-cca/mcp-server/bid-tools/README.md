# CCA Bid Tools MCP Server

Offline calculation tools for the `bidder` skill. The server makes no network calls, holds no keys, and runs no shell commands: the agent reads chain data with `cast`, then passes it here. Every tool is a pure function in `logic.py`, `errors.py`, `exits.py`, `txbuilder.py`, `scan.py`, `rescue.py` or `monitor.py`. The server builds unsigned transactions but never signs or sends them.

Large integers (Q96 prices, supplies, raw amounts) go in and come out as decimal strings, because JSON numbers above 2^53 lose precision in many clients.

## Setup

```bash
cd packages/plugins/uniswap-cca/mcp-server/bid-tools
./setup.sh
python3 server.py
```

Requires Python 3.10+ and `mcp` (see `requirements.txt`). Everything except `server.py` uses only the standard library.

## Tools

| Tool                     | Input                                                        | Output                                                                      |
| ------------------------ | ------------------------------------------------------------ | --------------------------------------------------------------------------- |
| `verify_auction_created` | `auction`, and the log's `emitter`, `topics`, `data`         | Factory version, token, total supply, every `AuctionParameters` field       |
| `vet_auction`            | The `AuctionCreated` log, live state, measured block time    | `verdict` (pass, warn, fail) and one check per bidder-side risk             |
| `plan_bid_price`         | Max price, decimals, clearing price, tick spacing, supply    | Tick-aligned Q96 bid price and problems named after contract errors         |
| `convert_price`          | `price` or `price_q96`, decimals                             | Both forms                                                                  |
| `decode_supply_schedule` | `auction_steps_data`, start and end block                    | Steps with block ranges, final-block share, rule violations                 |
| `explain_revert`         | `revert_data`                                                | Error name, meaning, next step; untrusted text sanitized                    |
| `decode_token_text`      | Raw `name()` or `symbol()` hex                               | Sanitized text (64 characters) and flags                                    |
| `build_bid`              | Auction, currency, sender, owner, amount, prices, allowances | Ordered unsigned steps: missing approvals, then `submitBid`                 |
| `plan_exit`              | Bid, auction state, checkpoints from the bid's start         | One action (exit, partial exit with hints, claim, wait) and its transaction |
| `build_claim_batch`      | Auction, owner, bid ids                                      | One unsigned `claimTokensBatch`                                             |
| `build_bid_scan`         | Auction, first bid id, count (up to 500)                     | One read-only Multicall3 `aggregate3` call over `bids(uint256)`             |
| `decode_bid_scan`        | Scan result, first bid id, optional owner                    | Decoded bids; ids that reverted do not exist yet                            |
| `monitor_bids`           | Live state, the owner's bids, the previous snapshot          | Status and action per bid, alerts, next check time, snapshot                |
| `plan_rescue`            | Auction, owner, state, checkpoints, the owner's bids         | Status and ordered unsigned steps: exits, then one claim                    |

## Provenance

`verify_auction_created` accepts a log only if it was emitted by one of the four official factories (v1.0.0 to v2.1.0, same address on every supported chain), has the `AuctionCreated` topic, and names the auction being checked. Every factory version emits `abi.encode(AuctionParameters)` with recipients already resolved, so the log is both the proof and the configuration. `requiredCurrencyRaised` has no getter on the auction, so this is the only on-chain source for it.

The decoder is strict: every offset and length is bounds-checked, addresses must have clean upper bits, and integers must fit their Solidity types.

## Tests

```bash
python3 test_logic.py
python3 test_errors.py
python3 test_exits.py
python3 test_txbuilder.py
python3 test_scan.py
python3 test_rescue.py
python3 test_monitor.py
```

Or through Nx: `bunx nx run uniswap-cca:test`.

`fixtures/auction_created_mainnet.json` holds one real Ethereum `AuctionCreated` log per factory version. The tests check that decoding each one reproduces the values the live auction returned, and that `max_bid_price` reproduces each auction's `MAX_BID_PRICE()`.

The error table in `errors.py` covers all 64 custom errors declared in CCA v2.1.0, plus Permit2's allowance errors and Solidity's `Error(string)` and `Panic(uint256)`. Every selector was checked with `cast sig`.

`txbuilder.py` encodes calldata itself (Python has no keccak in its standard library, so selectors are pinned); the tests compare its output with `cast calldata`. `exits.py` was checked on a local mainnet fork: after a large bid outbid a real bid on a real v1.0.0 auction, the planned `exitPartiallyFilledBid` hints were accepted by the contract.

To check the exit planner and rescue flow against real auctions yourself, see [`verify/`](./verify/README.md) (opt-in; uses the network and a local `anvil` fork).
