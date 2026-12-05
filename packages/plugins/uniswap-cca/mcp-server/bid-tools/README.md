# CCA Bid Tools MCP Server

Offline calculation tools for the `bidder` skill. The server makes no network calls, holds no keys, and runs no shell commands: the agent reads chain data with `cast`, then passes it here. Every tool is a pure function in `logic.py` or `errors.py`.

Large integers (Q96 prices, supplies, raw amounts) go in and come out as decimal strings, because JSON numbers above 2^53 lose precision in many clients.

## Setup

```bash
cd packages/plugins/uniswap-cca/mcp-server/bid-tools
./setup.sh
python3 server.py
```

Requires Python 3.10+ and `mcp` (see `requirements.txt`). `logic.py` and `errors.py` use only the standard library.

## Tools

| Tool                     | Input                                                     | Output                                                                |
| ------------------------ | --------------------------------------------------------- | --------------------------------------------------------------------- |
| `verify_auction_created` | `auction`, and the log's `emitter`, `topics`, `data`      | Factory version, token, total supply, every `AuctionParameters` field |
| `vet_auction`            | Configuration, live state, measured block time            | `verdict` (pass, warn, fail) and one check per bidder-side risk       |
| `plan_bid_price`         | Max price, decimals, clearing price, tick spacing, supply | Tick-aligned Q96 bid price and problems named after contract errors   |
| `convert_price`          | `price` or `price_q96`, decimals                          | Both forms                                                            |
| `decode_supply_schedule` | `auction_steps_data`, start and end block                 | Steps with block ranges, final-block share, rule violations           |
| `explain_revert`         | `revert_data`                                             | Error name, meaning, next step; untrusted text sanitized              |

## Provenance

`verify_auction_created` accepts a log only if it was emitted by one of the four official factories (v1.0.0 to v2.1.0, same address on every supported chain), has the `AuctionCreated` topic, and names the auction being checked. Every factory version emits `abi.encode(AuctionParameters)` with recipients already resolved, so the log is both the proof and the configuration. `requiredCurrencyRaised` has no getter on the auction, so this is the only on-chain source for it.

The decoder is strict: every offset and length is bounds-checked, addresses must have clean upper bits, and integers must fit their Solidity types.

## Tests

```bash
python3 test_logic.py
python3 test_errors.py
```

Or through Nx: `bunx nx run uniswap-cca:test`.

`fixtures/auction_created_mainnet.json` holds one real Ethereum `AuctionCreated` log per factory version. The tests check that decoding each one reproduces the values the live auction returned, and that `max_bid_price` reproduces each auction's `MAX_BID_PRICE()`.

The error table in `errors.py` covers all 64 custom errors declared in CCA v2.1.0, plus Permit2's allowance errors and Solidity's `Error(string)` and `Panic(uint256)`. Every selector was checked with `cast sig`.
