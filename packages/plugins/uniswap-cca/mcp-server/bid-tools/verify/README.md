# Mainnet Verification

`verify_mainnet.py` checks `cca-bid-tools` against real auctions. It is opt-in: it makes network calls and
starts a local `anvil` fork, so it is not part of the MCP server and does not run in CI.

Nothing reaches a real chain. Live reads are `eth_call`, and every transaction goes to the local fork from
an unlocked placeholder sender.

## Modes

| Mode     | What it checks                                                                                                                                                                                                                                                                                    |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `exits`  | Plans each sampled unexited bid with `plan_exit`, simulates the transaction on live state, then sends one exit and its claim on the fork                                                                                                                                                          |
| `rescue` | Drives the MCP server like an agent: scans the bids, picks an owner, calls `plan_rescue`, runs every step on the fork, and compares the auction's events with the owner's balances                                                                                                                |
| `bid`    | Bids on a live auction through the MCP server: proves provenance from the factory's `AuctionCreated` log, plans prices with `plan_bid_price`, sends every `build_bid` step on the fork, reads each bid back from `bids(id)`, and checks `monitor_bids` before and after another bidder outbids it |

The exit status is 1 if any plan, simulation, or fork step fails. In `rescue`, a gap between what the
auction's events say it released and what the owner received prints a warning: the token or currency does
not move like a plain ERC-20.

## Run

Requires `anvil` (Foundry) and, for `rescue` and `bid`, the packages in `../requirements.txt`.

```bash
bunx nx run uniswap-cca:verify-mainnet -- exits --chain ethereum \
  --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4 \
  --auction 0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b
bunx nx run uniswap-cca:verify-mainnet -- rescue --chain ethereum \
  --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
bunx nx run uniswap-cca:verify-mainnet -- bid --chain base \
  --auction 0x321822f6ac1f82586b79a24755302e6dcf9c5fcc \
  --auction 0x20b895a94d6b450968b294fa54d75ed037c1f686
```

In `bid` mode, a placeholder bidder is funded on the fork only: `anvil_setBalance` for native currency, and a
write to the ERC-20's balances slot for a token. For an ERC-20 currency it bids four times, covering each
Permit2 path of `build_bid`: no approvals, an existing approval (only `submitBid`), an approval with under 10
minutes left after a time warp (a new Permit2 approval), and a non-zero ERC-20 allowance below the amount (reset
to zero first). A second placeholder then bids three times the supply's worth at a higher tick. `monitor_bids`
must then report the earlier bids as outbid and raise an alert for each. Last, one more bid is placed on the
new clearing price. If the auction has a validation hook that rejects the bid, the decoded revert is reported
and the run does not fail. Provenance comes from Blockscout's creation transaction on Ethereum, because the
free RPC serves only recent logs there. On other chains it comes from `eth_getLogs` over the official
factories, walking back from the head in `--log-window` blocks.

Free public RPCs are the default; pass `--rpc` to use another. Unichain and Arbitrum default to
`mainnet.unichain.org` and `arb1.arbitrum.io`: publicnode keeps under 100 blocks of state on those chains, so
a fork from it stalls within a minute. On Arbitrum the fork gets code at the `ArbSys` precompile (`0x64`),
which anvil lacks and CCA reads its block number from.

## Reference Auctions

Results from Ethereum mainnet, 2026-12:

| Auction                                      | Shows                                                                                                                        |
| -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `0x74d1fbc555d8888b0ad87f5822dd1666498459e4` | A plain rescue: two exits and one batch claim; events and balances agree                                                     |
| `0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b` | `isGraduated()` reads false until the final checkpoint, then true; the planner reads the final state and exits partially     |
| `0x608c4e792c65f5527b3f70715dea44d3b302f4ee` | 21,218 bids scanned in 43 calls; its virtual token burns itself on claim and credits `pendingAtpBalance`, so a warning shows |

`exits` and `rescue` on other chains, 2026-12-06:

| Chain    | Auction                                      | Shows                                                                                                                                 |
| -------- | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Base     | `0xf212dfc1d5f7225f5bcbc14536437e501c1a9b85` | USDC: both bids exited but never claimed, so `rescue --owner` plans one `claimTokensBatch` and nothing else                           |
| Unichain | `0xa269dcb0eab265a835dae75a10cea58ce9ff4b93` | 57 bids, 69 checkpoints: partial-exit hints at three outbid checkpoints simulate; a rescue of two partial exits and one claim matches |
| Arbitrum | `0xc339b3bc427dd38bc20541454946bec514d4776f` | v1.1.0, USDC, 515 bids: every fork step needs the `ArbSys` stand-in; a rescue of four exits and one batch claim matches balances      |
| Sepolia  | `0x2b440ae4bca3b681c55602b8b169b10ceeefc758` | v1.1.0: a rescue of three partial exits with three different hint pairs, two full exits, and one batch claim; events match balances   |

`bid`, 2026-12-06 (no validation hook on any of them; every `build_bid` step succeeded on the fork):

| Chain    | Auction                                      | Shows                                                                                                                                                   |
| -------- | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Base     | `0x321822f6ac1f82586b79a24755302e6dcf9c5fcc` | USDC: all four Permit2 paths, then outbid and rebid; USDC's balances mapping is at slot 9                                                               |
| Base     | `0x20b895a94d6b450968b294fa54d75ed037c1f686` | Native, with an existing bid: the `prevTickPrice` hint is that bid's tick; a bid onto it at one tick above the clearing price is accepted               |
| Ethereum | `0xd4d5abcc17b7d2dc367dd7e9d567330aef4c00ea` | Native: created three blocks after its start block, so a log search from the start block back would miss it; after the outbid, a stale hint is accepted |
