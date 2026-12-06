# Findings From Real CCA Auctions

Building the bidder skill against live Ethereum, Base, Unichain and Arbitrum state turned up behaviour that documentation and unit tests would not have shown. Each finding changed the skill. Each is reproducible with the commands given.

## 1. `isGraduated()` Can Be Wrong After an Auction Ends

Until the end block is checkpointed, `isGraduated()` reflects the last recorded checkpoint, not the final one. On auction `0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b`, it read `false` after the auction ended. Simulating `checkpoint()` on a fork flipped it to `true`.

Why it matters: an agent that trusts the getter plans a full refund with `exitBid`, and the contract reverts with `CannotExitBid`. The skill reads the final state on a local fork (send `checkpoint()` from a placeholder, then read `isGraduated()` and the end checkpoint). The planner refuses to plan an ended auction without that final state, and asks for it instead.

Reproduce: `python3 hackathon/demo.py --auction 0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b` (step 3).

## 2. A Successful Claim Can Leave the Owner's Token Balance at Zero

Aztec's auction `0x608c4e792c65f5527b3f70715dea44d3b302f4ee` sells a virtual token. On claim, its `transfer` burns the tokens and credits `pendingAtpBalance(owner)`, to be converted later. The claim succeeds, and the `TokensClaimed` event reports the amount, but `balanceOf(owner)` does not move.

Why it matters: an agent that previews a claim by balance changes tells the user they get nothing. The skill previews from the auction's own `BidExited` and `TokensClaimed` events, compares them with balance changes, and warns on a mismatch rather than calling funds lost or safe.

Reproduce: `bunx nx run uniswap-cca:verify-mainnet -- rescue --chain ethereum --auction 0x608c4e792c65f5527b3f70715dea44d3b302f4ee` (prints a warning; events show 251,116.6 tokens released, balance +0).

## 3. Free Public RPCs Do Not Serve Old Logs

Finding a wallet's bids from `BidSubmitted` logs fails on free endpoints. publicnode answers 403 for archive ranges, drpc caps a query at 100 blocks, and others error. The skill reads `bids(uint256)` for every id through Multicall3 (`0xcA11bde05977b3631167028862bE2a173976CA11`, same address on every supported chain), 500 per `eth_call`. That reads 21,218 bids of the Aztec auction in 43 calls, on any RPC.

The same limit shapes provenance. The `AuctionCreated` log is the only proof that an auction is official, and the factory keeps no registry. The skill reads it from the creation transaction's receipt (served at any age), found via Blockscout on Ethereum, Unichain and Sepolia, or a log search on Base and Arbitrum. Arbitrum's official RPC serves full log history. Base's free RPC serves logs only from about block 53,000,000 (late October 2026), and no free Base source was found for older ones, so an older Base auction needs the user's own archive RPC.

## 4. The Configurator Assumed 2 s Blocks on Base and Arbitrum

Measured over 1,000 blocks on 2026-12-05: Base 0.2 s, Arbitrum 0.248 s, Unichain Sepolia 1.0 s. The existing `configurator` skill used 2 s for all three, so a "2-day" auction on Base would have run about 4.8 hours. The fix is on its own branch, `fix/cca-configurator-block-times`: measured values, plus a live measurement before converting durations. The bidder skill measures block time and never assumes it.

The correct block counts expose a second limit: `mps` is a whole number per block, so long auctions on fast chains skew the supply curve. Seven days on Base (3,024,000 blocks) puts 26.3% in the final block instead of 30%, and splitting into fewer steps does not help. At 30 days on Base the old generator went further wrong: it produced negative rates, an invalid schedule. It could also emit zero-length steps, which the contract rejects (`StepBlockDeltaCannotBeZero`). The fix, on `fix/cca-supply-schedule-precision`, splits any step that rounds badly into two sub-steps at rates `n` and `n + 1`, so each step's total is exact. Seven days on Base now gives 30.00% in the final block and 5.8333% per step, in 24 elements. Schedules that were already within tolerance are unchanged byte for byte. Checked on 4,000 random inputs: every total is exactly 10,000,000 and every element fits the contract's limits.

Arbitrum needed one more check. Solidity's `block.number` returns an L1 estimate there, but CCA counts L2 blocks. An ended Arbitrum auction recorded its final checkpoint at L2 block 528,862,293, so the 0.25 s L2 block time is the right one to convert with.

Reproduce: `cast block latest --field timestamp` against `cast block <latest - 1000>` on `https://base-rpc.publicnode.com`.

## 5. Configurations That Pass Deployment but Fail Bidders

- An Ethereum auction was configured with Base's USDC address as its currency. That address has no code on Ethereum. The vetting check now reads `cast code` for the currency and fails such auctions.
- About 5% of 553 real Ethereum and Unichain auctions were created after their own start block, by up to a few hundred blocks. A log search for the creation event that only looks before the start block misses them, so the skill also checks the window just after it.

## 6. Security Review

An independent review of the skill and MCP server found no high-severity issue, plus four medium and two low ones. All six were fixed:

| Finding                                                                             | Fix                                                                                                                        |
| ----------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `vet_auction` took the factory version as a string, so provenance could be asserted | It takes the raw `AuctionCreated` log and decodes provenance and configuration itself                                      |
| One RPC was the only source of truth                                                | An RPC the user supplies is cross-checked against a public one (same receipt, same `cast codehash`)                        |
| Token text and `cast` revert text reached the agent unsanitized                     | `decode_token_text` reads raw hex; revert text is capped at 64 characters; source and explorer data are untrusted          |
| "Never sends" was prose only, and the fork port could collide with a real node      | A skill-scoped `PreToolUse` hook enforces fork-only writes; the fork moved to port 28545 and is verified before each write |
| Bid amounts in raw units only; balance checked only for ERC-20                      | Amount confirmed in human units; balance required for native bids too                                                      |
| Variable names inconsistent; Permit2 allowance reused at the edge of expiry         | One variable list; reuse only with 10 minutes or more left                                                                 |

A second review then targeted the hook itself. Twelve commands got past it, among them `cast mktx -l` (anvil keeps the forked chain id, so a transaction signed for the fork is valid on the real chain), a `#` inside a word that the parser read as a comment, `ca''st`, `${IFS}` and `xargs cast`. The hook now refuses `mktx` and `publish` outright, checks each line separately, and refuses cast in any form it cannot follow. All twelve are regression tests. A hook cannot fully parse a shell, so the skill's `Bash(cast:*)` permission is the second layer: a disguised command does not match it, and Claude Code asks the user first.

## 7. Real Bids on Live Auctions

`verify_mainnet.py bid` forks a chain and runs the bidder's whole path against a live auction: provenance from the `AuctionCreated` log, `plan_bid_price`, `build_bid`, each step sent from a funded placeholder, the stored bid read back, an outbid, and `monitor_bids` before and after. It passed on Base USDC `0x321822f6ac1f82586b79a24755302e6dcf9c5fcc` in all four Permit2 paths (fresh, reuse, renew near expiry, reset a partial allowance), on Base native `0x20b895a94d6b450968b294fa54d75ed037c1f686`, and on Ethereum native `0xd4d5abcc17b7d2dc367dd7e9d567330aef4c00ea`. Each stored bid had the right owner, price and `amount << 96`, and the auction received the exact amount.

Two details from these runs:

- The Ethereum auction was created three blocks after its start block, so a log search that walks back from `startBlock` misses it. The check walks back from the chain head.
- USDC lowers even an unlimited ERC-20 allowance on each transfer, so "approved once" does not stay true. `build_bid` reads the current allowance every time.

Reproduce: `python3 verify/verify_mainnet.py bid --chain ethereum --auction 0xd4d5abcc17b7d2dc367dd7e9d567330aef4c00ea` from `mcp-server/bid-tools`.

## 8. Exits and Rescues on Base, Unichain, Arbitrum and Sepolia

The `exits` and `rescue` checks pass on ended auctions across all four chains, through every factory version. Planned exits simulate against the live chain, then exit and claim on a fork, and the events match the balance changes:

| Chain    | Auctions checked | Highlights                                                                                                                    |
| -------- | ---------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| Unichain | 6                | 28 plans simulated, partial exits at three different outbid checkpoints, USDC refunds of an auction that did not graduate     |
| Base     | 5                | Native and USDC, graduated and not, an owner whose bids were exited but never claimed                                         |
| Arbitrum | 4                | A 515-bid USDC auction, and a second virtual token whose claim burns the token, caught by the balance-mismatch warning        |
| Sepolia  | 4                | One owner's 375 exits and a single 375-bid `claimTokensBatch` within 8M gas; `isGraduated()` flipping at the final checkpoint |

Arbitrum did not pass at first. CCA reads its block number from the `ArbSys` precompile at `0x64` (`arbBlockNumber()`), which anvil does not have, so every checkpoint, exit and claim reverted on the fork with `InvalidFEOpcode` while live simulations succeeded. Putting code at `0x64` that returns `NUMBER`, then mining one block, fixes it: in blocks anvil mines, `NUMBER` is the L2 number. The skill now does this on Arbitrum forks.

Two RPC limits also break forks. publicnode keeps under 100 blocks of state on Unichain and Arbitrum, so about a minute after a fork starts, every call fails with "Archive requests require a personal token". The skill forks those chains from `mainnet.unichain.org` and `arb1.arbitrum.io`.

Reproduce: `python3 verify/verify_mainnet.py exits --chain arbitrum --auction 0x07a1f88cbfca904b6d1b3039d98c4201f8a7311a` from `mcp-server/bid-tools`.

## 9. The Configurator's USDC Price Example Was a Billion Times Too High

The repo's evals had stopped running: every suite pinned `claude-sonnet-4-5-20250929`, retired on 2026-11-30. Moving the bidder and configurator suites to Claude Sonnet 5.5 needed two changes. promptfoo sends `temperature: 0` unless thinking is on, and Sonnet 5.5 rejects a non-default temperature, so the suites use adaptive thinking. A safety classifier also refused two adversarial cases outright, so the suites enable the API's server-side refusal fallback.

The first configurator run then failed on arithmetic. The model priced 0.01 USDC per 18-decimal token at about 7.9e23 instead of 7.9e14. It had copied the skill's own worked example, which gave `Q96 * 0.1 / 10^12` as `7922816251426433759354395`; the value is `7922816251426433`. A USDC auction configured from that example would open with a floor price no one could bid at. The example is fixed on `fix/cca-configurator-block-times`, in integer math, and the skill now says to compute Q96 values with a tool and check them by converting back.

Results on Claude Sonnet 5.5 (2026-12-06): bidder 13 of 13, configurator 2 of 2.

Reproduce: `python3 -c "print(2**96 // 10 // 10**12)"` prints `7922816251426433`.
