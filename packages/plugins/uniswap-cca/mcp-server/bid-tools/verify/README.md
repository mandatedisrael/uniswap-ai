# Mainnet Verification

`verify_mainnet.py` checks `cca-bid-tools` against real auctions. It is opt-in: it makes network calls and
starts a local `anvil` fork, so it is not part of the MCP server and does not run in CI.

Nothing reaches a real chain. Live reads are `eth_call`, and every transaction goes to the local fork from
an unlocked placeholder sender.

## Modes

| Mode     | What it checks                                                                                                                                                                     |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `exits`  | Plans each sampled unexited bid with `plan_exit`, simulates the transaction on live state, then sends one exit and its claim on the fork                                           |
| `rescue` | Drives the MCP server like an agent: scans the bids, picks an owner, calls `plan_rescue`, runs every step on the fork, and compares the auction's events with the owner's balances |

The exit status is 1 if any plan, simulation, or fork step fails. In `rescue`, a gap between what the
auction's events say it released and what the owner received prints a warning: the token or currency does
not move like a plain ERC-20.

## Run

Requires `anvil` (Foundry) and, for `rescue`, the packages in `../requirements.txt`.

```bash
bunx nx run uniswap-cca:verify-mainnet -- exits --chain ethereum \
  --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4 \
  --auction 0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b
bunx nx run uniswap-cca:verify-mainnet -- rescue --chain ethereum \
  --auction 0x74d1fbc555d8888b0ad87f5822dd1666498459e4
```

Free public RPCs are the default; pass `--rpc` to use another.

## Reference Auctions

Results from Ethereum mainnet, 2026-12:

| Auction                                      | Shows                                                                                                                        |
| -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `0x74d1fbc555d8888b0ad87f5822dd1666498459e4` | A plain rescue: two exits and one batch claim; events and balances agree                                                     |
| `0x3492029f67eb4c7f2b2ea6180ddfb14b4fba5a0b` | `isGraduated()` reads false until the final checkpoint, then true; the planner reads the final state and exits partially     |
| `0x608c4e792c65f5527b3f70715dea44d3b302f4ee` | 21,218 bids scanned in 43 calls; its virtual token burns itself on claim and credits `pendingAtpBalance`, so a warning shows |
