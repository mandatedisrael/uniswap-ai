# Uniswap CCA MCP Servers

This directory contains MCP (Model Context Protocol) servers for the uniswap-cca plugin.

## Structure

```text
mcp-server/
├── supply-schedule/    # CCA supply schedule generation
│   ├── server.py
│   ├── requirements.txt
│   ├── setup.sh
│   └── README.md
├── bid-tools/          # Offline calculations for bidders
│   ├── server.py
│   ├── logic.py
│   ├── errors.py
│   ├── fixtures/
│   ├── requirements.txt
│   ├── setup.sh
│   └── README.md
└── README.md           # This file
```

## Available Servers

### supply-schedule

Generates supply schedules for CCA (Continuous Clearing Auction) contracts.

**Tools:**

- `generate_supply_schedule`: Generate standard supply schedule
- `encode_supply_schedule`: Encode supply schedules to bytes for onchain deployment

**Setup:**

```bash
cd supply-schedule
./setup.sh
```

**Requirements:**

- Python 3.10+
- pip3

### bid-tools

Offline provenance, vetting, price, bid, exit, claim, and revert calculations for the `bidder` skill. No network access, no keys, no signing.

**Tools:**

- `verify_auction_created`: Verify an `AuctionCreated` log came from an official factory and decode the auction's configuration
- `vet_auction`: Check an auction against every bidder-side risk and return a verdict
- `plan_bid_price`: Turn a max price into a tick-aligned Q96 bid price
- `convert_price`: Convert between human and Q96 prices
- `decode_supply_schedule`: Decode and check `auctionStepsData`
- `explain_revert`: Explain CCA, Permit2, and Solidity revert data
- `build_bid`: Build the unsigned approvals and `submitBid` for one bid
- `plan_exit`: Decide a bid's next step and compute `exitPartiallyFilledBid` checkpoint hints
- `build_claim_batch`: Build one `claimTokensBatch` for several exited bids
- `build_bid_scan`: Build one read-only Multicall3 call that reads up to 500 bids
- `decode_bid_scan`: Decode that call's result and filter by owner
- `plan_rescue`: Plan every exit and one claim for all of a wallet's bids in an auction

**Setup:**

```bash
cd bid-tools
./setup.sh
```

## Adding New Servers

To add a new MCP server:

1. Create a new directory: `mcp-server/new-server/`
2. Add server implementation: `server.py` or `index.js`
3. Add dependencies: `requirements.txt` or `package.json`
4. Add setup script: `setup.sh`
5. Add documentation: `README.md`
6. Update `../.mcp.json` with new server configuration

Example `.mcp.json` entry:

```json
{
  "mcpServers": {
    "new-server-name": {
      "type": "stdio",
      "command": "python3",
      "args": ["-u", "mcp-server/new-server/server.py"],
      "env": {},
      "description": "Description of what this server does"
    }
  }
}
```

## Architecture

Each MCP server:

- Has a focused, single purpose
- Runs as an independent process
- Provides one or more related tools
- Can use different languages/dependencies

See [MCP Documentation](https://modelcontextprotocol.io/) for more details.
