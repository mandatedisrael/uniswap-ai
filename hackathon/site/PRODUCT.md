# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Static HTML/CSS/JS with no build step, deployed to Vercel (confirmed). The browser reads chains directly from public RPCs; no backend.

## Users

Primary: ETHGlobal "Agentic Markets" judges and Uniswap reviewers deciding whether CCA Bidder deserves a prize. They arrive from the submission form, have minutes, and must understand the gap, see proof, and know how to try it (confirmed: judges first).

Secondary: developers running a coding agent (Claude Code, Codex, Cursor, Gemini CLI and others) who want to bid in a Uniswap CCA safely.

## Product Purpose

CCA Bidder is an agent skill, inside Uniswap's own `uniswap-cca` plugin, for the bidder's side of Uniswap's Continuous Clearing Auctions. Uniswap shipped agent skills for auction creators (`configurator`, `deployer`) and nothing for bidders. This skill lets any coding agent vet an auction, place a valid bid, monitor it, and exit and claim every last unit, while the user signs every transaction. The site is the live deployment for the hackathon submission.

## Positioning

It proves an auction's provenance from the factory's `AuctionCreated` log in the creation receipt rather than trusting getters, does exact Q96 tick math offline, previews every transaction on a local fork, and a hook blocks the agent from ever sending to a real network or touching a key. Agent-agnostic Markdown, not a Claude-only feature.

## Operating Context

Installed as a Claude Code plugin (`/plugin marketplace add mandatedisrael/uniswap-ai`, `/plugin install uniswap-cca@uniswap-ai`) or as a standalone skill (`npx skills add mandatedisrael/uniswap-ai --skill bidder`). Works in a terminal or the Claude desktop app's Code tab. Needs Foundry (`cast`, `anvil`) and Python 3.10+ with `mcp`. Chains: Ethereum, Base, Unichain, Arbitrum One, Sepolia. Factories v1.0.0, v1.1.0, v2.0.0, v2.1.0.

## Capabilities and Constraints

- Never signs or sends; hands the user `cast send … --ledger` commands. Never asks for keys.
- 14 offline MCP tools: provenance decoding, 13-risk vetting, Q96 price and tick math, supply-schedule decoding, revert explanation, unsigned transaction builder, exit hints, bid scan, rescue planning, monitoring.
- The site itself is read-only: no wallet connection, no transactions.

## Evidence on Hand

All from `hackathon/README.md` and `hackathon/FINDINGS.md` (real, dated December 2026): 128 real unexited bids simulated with no reverts; 43 exit-then-claim lifecycles matching `TokensClaimed`; real bids on forks of three live auctions; rescues on Base, Unichain, Arbitrum, Sepolia across all four factory versions including a 375-bid batch claim; 21,218 bids scanned in 43 calls; 128 unit tests; 13/13 evals on Claude Sonnet 5.5 (8 adversarial); security review with 6 issues fixed and 12 guard bypasses closed; findings such as stale `isGraduated()`, the 2 s block-time assumption, and the configurator's USDC example being 10^9 too high (Uniswap issue #166). No testimonials, users, or endorsements exist; none may be invented. Agent activity shown in animations is illustrative and must be labelled as such.

## Product Principles

- Prove, don't trust: provenance from logs, numbers from the chain.
- The human signs: the agent plans and previews, never sends.
- Any agent: plain Markdown and standard tools, no vendor lock-in.
- Every last unit back: exits and claims are first-class, not an afterthought.
