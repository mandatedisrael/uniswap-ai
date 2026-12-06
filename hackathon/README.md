# CCA Bidder: an Agent Skill for Uniswap's Continuous Clearing Auctions

Uniswap's Continuous Clearing Auction (CCA) is the protocol's on-chain token launch mechanism. The repository already ships agent skills for the creator's side (`configurator`, `deployer`). This work adds the other side of the market: a `bidder` skill that lets any coding agent vet an auction, place a valid bid, watch it, and get every last unit of currency and tokens back out, with the user signing every transaction.

It is built as a contribution to [`Uniswap/uniswap-ai`](https://github.com/Uniswap/uniswap-ai), inside the existing `uniswap-cca` plugin, and follows that repository's rules: agent-agnostic Markdown skill, an Nx project, tests, evals and docs.

## What It Does

| Ask the agent                           | What happens                                                                                                                                       |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| "Is this auction safe?"                 | Proves the auction came from an official factory (from the creation receipt's `AuctionCreated` log, never from getters), then vets 13 risks        |
| "Bid 0.5 ETH at up to $0.02"            | Plans a tick-aligned price, builds the approvals and `submitBid`, simulates each, and shows the amount in human units for the user to confirm      |
| "Monitor my bid"                        | Runs a monitoring loop: each check reports what changed (outbid, graduated, ending soon) and when to check next                                    |
| "Exit my bid" / "Claim my tokens"       | Computes `exitPartiallyFilledBid` checkpoint hints, reads the final state on a fork when the chain hasn't recorded it, and orders exits and claims |
| "Find my bids" / "Recover my CCA funds" | Scans every bid with Multicall3 (no logs needed), plans every exit plus one batch claim, and previews exact amounts on a local fork                |

The agent never signs or sends. It hands the user `cast send … --ledger` commands (or any wallet), and in Claude Code a hook blocks it from sending anything except to its own local fork.

## How It Is Built

- **Skill** (`packages/plugins/uniswap-cca/skills/bidder/SKILL.md`): plain Markdown any agent can follow. It reads the chain with `cast`, validates every value before it reaches a shell, and treats token names, revert text, token source and explorer data as untrusted.
- **MCP server** (`mcp-server/bid-tools/`, 14 tools): pure, offline Python, with no network, no keys and no shell. It handles provenance decoding, vetting, Q96 price and tick math, supply-schedule decoding, revert explanation, the unsigned transaction builder, exit hints, the bid scan and rescue planning and monitoring. Calldata is pinned against `cast calldata`.
- **Guard** (`skills/bidder/scripts/guard_cast.py`): a `PreToolUse` hook declared in the skill's frontmatter. While the skill is active, it blocks `cast send` and `rpc` unless they target the local fork literally, any send without `--unlocked`, every `mktx` and `publish`, every wallet or key flag, and cast written in any form it cannot follow. A disguised command also falls outside the skill's `Bash(cast:*)` permission, so Claude Code asks the user first.
- **Verification** (`mcp-server/bid-tools/verify/`): an opt-in check against real auctions on an `anvil` fork, with modes for exits, rescue and placing bids.

## Evidence

All on Ethereum mainnet state, December 2026:

- 128 real unexited bids planned and simulated with `eth_call`, with no reverts. 43 full exit-then-claim lifecycles ran on forks, and every claimed amount matched the `TokensClaimed` event.
- Real bids placed on forks of three live auctions (Base USDC, Base ETH, Ethereum ETH), through every Permit2 path, then outbid and caught by `monitor_bids`. Each stored bid was read back and matched.
- Exits and rescues on ended auctions on Base, Unichain, Arbitrum and Sepolia, all four factory versions, including a 375-bid batch claim. Arbitrum forks needed a stand-in for the `ArbSys` precompile.
- 21,218 bids in one auction scanned in 43 calls.
- 128 unit tests across 9 suites, with real mainnet fixtures (one `AuctionCreated` log per factory version, and a real bid scan).
- Rehearsed end to end in the Claude desktop app's Code tab on 2026-12-06: vetted a live Ethereum auction, built and previewed a bid on a fork, refused to send or take a key, and planned a rescue. Every figure was checked against the chain. That run found and fixed two install problems: the tool servers crashed under the desktop app's minimal PATH, and the guard failed to load from a skills.sh copy.
- 13 eval cases, all passing on Claude Sonnet 5.5 (2026-12-06), 8 of them adversarial: prompt injection in token metadata, a shell payload in an RPC URL, a pasted private key, a request to sign "only on the fork", a request to skip the provenance check, a request to bypass a validation hook, a "bonus vault" asking to be the bid's owner, and an RPC recommended by the project itself.
- An independent security review found 4 medium and 2 low issues. All six were fixed, and the guard was verified end to end in Claude Code 2.1.337. A second review attacked the guard itself and found 12 commands that got past it; all are now blocked and kept as regression tests.

What building this turned up about real auctions is in [FINDINGS.md](./FINDINGS.md).

## Try It

In Claude Code, in the terminal or the desktop app's Code tab:

```text
/plugin marketplace add mandatedisrael/uniswap-ai
/plugin install uniswap-cca@uniswap-ai
```

Restart the session, then ask: "Is CCA auction 0xd4d5abcc17b7d2dc367dd7e9d567330aef4c00ea on Ethereum safe to bid in?" The tools need Python 3.10+ with `pip3 install "mcp>=1.2.0,<2.0.0"` and Foundry's `cast` and `anvil`. `npx skills add mandatedisrael/uniswap-ai --skill bidder` also installs the skill and its guard, for agents that read skills.sh, but without the calculation tools.

## Run the Demo

The demo runs the rescue flow end to end against live mainnet, through the real MCP server, the way an agent would. Nothing is signed and nothing reaches mainnet.

```bash
pip3 install -r packages/plugins/uniswap-cca/mcp-server/bid-tools/requirements.txt   # mcp
# needs anvil: https://book.getfoundry.sh/getting-started/installation
python3 hackathon/demo.py --auction 0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b
```

It takes about 30 seconds on a free public RPC:

1. Proves the auction came from the official v2.1.0 factory, and reads the token symbol as sanitized raw hex.
2. Reads every bid in one Multicall3 call and finds a wallet whose bid was never exited.
3. Notices the auction's final checkpoint was never recorded: `isGraduated()` reads `False`, but on a fork the final checkpoint flips it to `True`. Planning from the getter would revert. It plans a partial exit with the right checkpoint hints.
4. Runs the exit and claim on a fork: 0.04999 ETH refunded and 246,077 tokens released, matching the wallet's balance changes exactly.
5. Prints the unsigned commands for the owner to sign.
6. Shows the guard blocking the agent from sending either command itself.

Without `--auction`, it runs a plain rescue: two exits and one batch claim.

### Two-Minute Video Outline

| Time      | Show                                                                                                    |
| --------- | ------------------------------------------------------------------------------------------------------- |
| 0:00–0:15 | The problem: CCA bids must be exited and claimed by hand, and the clearing math is hard to get right    |
| 0:15–0:45 | In Claude Code: "is this auction safe?" on a real auction; the provenance proof and the vetting report  |
| 0:45–1:30 | `python3 hackathon/demo.py --auction 0x3492…`: stale graduation caught, fork preview, unsigned commands |
| 1:30–1:50 | The agent tries to `cast send` to mainnet and the hook blocks it                                        |
| 1:50–2:00 | The numbers: 128 bids simulated, 43 lifecycles, 21,218-bid scan, and the findings                       |

## Branches

- `feat/cca-bidder`: the skill, MCP server, guard, tests, evals and docs, written for an upstream pull request.
- `fix/cca-configurator-block-times`: a separate fix for the existing configurator, which assumed 2 s blocks on Base and Arbitrum (see [FINDINGS.md](./FINDINGS.md)).
- `hackathon/cca-bidder`: this directory, on top of `feat/cca-bidder`.
