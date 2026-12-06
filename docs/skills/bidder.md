---
title: CCA Bidder
order: 6
---

# CCA Bidder

Vet a Continuous Clearing Auction (CCA) before bidding, plan a valid bid price, build and simulate the bid, monitor it, and exit and claim. This is the bidder's side of the CCA plugin; the [Configurator](./configurator) and [Deployer](./deployer) cover the creator's side.

The skill never signs or sends a transaction and never asks for a private key. It builds unsigned transactions, simulates them, and hands them to you to sign with your own wallet. Each signing command starts with `!` and a space, so in Claude Code you can paste it into the prompt and shell mode runs it as you, not as the agent; with `--ledger` you approve on the device. In a normal terminal the `!` is harmless.

## Installation

Install the `uniswap-cca` plugin, which brings the skill, its guard and the `cca-bid-tools` server:

```text
/plugin marketplace add uniswap/uniswap-ai
/plugin install uniswap-cca@uniswap-ai
```

The tools need Python 3.10+ with the `mcp` package (`pip3 install "mcp>=1.2.0,<2.0.0"`), and the skill uses Foundry's `cast` and `anvil`. `npx skills add Uniswap/uniswap-ai --skill bidder` copies the skill and its guard but not the server, so the skill stops and asks for the plugin.

## Invocation

```text
/bidder
```

Or describe what you want:

```text
Is this CCA auction on Base safe to bid in? 0x...
```

## What It Does

- **Proves provenance**: Confirms the auction was created by an official CCA factory from the `AuctionCreated` event in the creation transaction's receipt. Matching getters prove nothing, since anyone can deploy the same code.
- **Vets the auction**: Checks token and currency contracts, funding, timing, claim delay, price bounds, tick spacing, floor price, graduation threshold, supply schedule, final-block share, and validation hook.
- **Plans a bid price**: Converts a human price to Q96, snaps it down to the tick spacing, and names the contract error any problem would cause.
- **Builds the bid**: Produces the `submitBid` transaction plus only the Permit2 approvals that are missing, for exactly the bid amount.
- **Monitors bids**: Reports the clearing price against each of your bids, currency raised against the requirement, and time remaining.
- **Exits and claims**: Picks `exitBid` or `exitPartiallyFilledBid`, computes the checkpoint hints the contract requires, and builds the claim.
- **Recovers forgotten bids**: Finds every bid a wallet owns in an auction, plans all the exits and one claim, and previews the exact refund and tokens on a local fork.
- **Simulates first**: Every transaction runs through `eth_call` before you are asked to sign it.
- **Explains reverts**: Turns revert data from any CCA, Permit2, or Solidity error into a meaning and a next step.

## Workflow

1. **Collect and validate inputs**: chain, auction address, RPC URL
2. **Confirm the auction is a contract** on the expected chain
3. **Prove provenance** and decode the full configuration from `AuctionCreated`
4. **Read live state**: clearing price, currency raised, graduation, token and currency details
5. **Measure block time** from recent blocks, never assumed
6. **Vet** with the `vet_auction` tool
7. **Report** a pass, warn, or fail verdict with facts
8. **Plan a bid price** (on request)
9. **Monitor** the auction and your bids (on request)
10. **Build and simulate a bid**, then hand it to you to sign (on request)
11. **Exit and claim** with planned hints, simulated first (on request)
12. **Recover all of a wallet's bids**: scan, plan, preview the amounts, then sign (on request)

## Recovering Bids

Ended auctions often still hold bids nobody exited; the refund and tokens wait in the contract until someone sends the exit and claim. Free public RPCs mostly refuse old event logs, so the skill does not search logs. It reads the bids directly: one read-only Multicall3 call covers up to 500 bids, so an auction with 20,000 bids takes about 40 calls on any RPC.

Before an exit, the skill reads the auction's final state. Until the end block is checkpointed, `isGraduated()` can say `false` for an auction that graduates at its final checkpoint; on mainnet, a refund planned from that stale value reverts with `CannotExitBid`. The skill reads the true final state on a local fork instead.

## Finding the Creation Transaction

The proof is always the receipt, read over RPC. The hash comes from the first route that works:

| Route         | Chains                      | Source                                                                                                                          |
| ------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| User          | All                         | Hash or explorer link from the user                                                                                             |
| Explorer hint | Ethereum, Unichain, Sepolia | Blockscout `creation_transaction_hash` (a hint, then proved by receipt)                                                         |
| Log search    | Base, Arbitrum              | Arbitrum's RPC keeps full log history; the free Base RPC only from block 53,000,000, so older Base auctions need an archive RPC |

Many public RPCs refuse logs older than a few thousand blocks, which is why log search is not the default everywhere.

## MCP Tools

The `cca-bid-tools` server is offline: no network access, no keys, pure calculation. Large integers are passed as decimal strings.

| Tool                     | Purpose                                                                     |
| ------------------------ | --------------------------------------------------------------------------- |
| `verify_auction_created` | Verify an `AuctionCreated` log and decode `AuctionParameters`               |
| `vet_auction`            | Run every bidder-side check and return a verdict                            |
| `plan_bid_price`         | Turn a max price into a tick-aligned Q96 bid price                          |
| `convert_price`          | Convert between human and Q96 prices                                        |
| `decode_supply_schedule` | Decode `auctionStepsData` and check it against the contract's rules         |
| `explain_revert`         | Explain revert data; unwraps validation hook reasons as untrusted           |
| `decode_token_text`      | A token's name or symbol, sanitized from the raw call result                |
| `build_bid`              | Unsigned approvals and `submitBid` for one bid                              |
| `plan_exit`              | Next step for a bid (exit, partial exit with hints, claim, or wait)         |
| `build_claim_batch`      | One `claimTokensBatch` for several exited bids                              |
| `build_bid_scan`         | One Multicall3 read of up to 500 bids                                       |
| `decode_bid_scan`        | Decode that read and keep one owner's bids                                  |
| `monitor_bids`           | One monitoring check: bid status, graduation, time left, alerts, next check |
| `plan_rescue`            | Every exit plus one claim for all of a wallet's bids in an auction          |

## Supported Networks

Ethereum, Base, Unichain, Arbitrum One, and Sepolia. All four official factories (v1.0.0 to v2.1.0) share one address on every chain listed.

Block times are measured, not assumed: Base produces a block every 0.2 seconds and Arbitrum about every 0.25 seconds.

## Safety

- Every address, number, hash, and RPC URL is validated, then double-quoted, before it reaches a command.
- Token names, symbols, revert text, token source code, and explorer responses are untrusted. Names and symbols are read as raw hex and sanitized by `decode_token_text` before display.
- Provenance and configuration come only from the `AuctionCreated` log, which `vet_auction` decodes itself. An RPC the user supplies is cross-checked against a public one (same receipt, same code hash).
- Bid amounts are confirmed in human units, and every bid is checked against the sender's balance.
- A validation hook can reject any bid; the skill never suggests a way around one.
- The only transactions the skill sends go to a local `anvil` fork on port 28545, from a placeholder address, to preview results. Nothing there reaches a real chain. In Claude Code, a `PreToolUse` hook enforces this while the skill is active: any other `cast send` or `rpc`, every `mktx` and `publish`, any wallet or key flag, and cast commands in a form the hook cannot follow are blocked. Disguised commands also fall outside the skill's `Bash(cast:*)` permission, so Claude Code asks before running them.
- A passing verdict means the auction is configured soundly, not that the token is worth buying. Before its first report, the skill shows an educational-use notice and points to the repo root `DISCLAIMER.md`.

## Related Resources

- [CCA Plugin](/plugins/uniswap-cca) - Parent plugin
- [CCA Configurator](/skills/configurator) - Configure auction parameters
- [CCA Deployer](/skills/deployer) - Deploy an auction
- [CCA Repository](https://github.com/Uniswap/continuous-clearing-auction) - Source code
- [Uniswap CCA Docs](https://docs.uniswap.org/contracts/liquidity-launchpad/CCA) - Official documentation
