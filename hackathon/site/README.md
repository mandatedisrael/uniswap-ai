# CCA Bidder Site

The live deployment for the hackathon submission: a static page that explains the `bidder` skill and checks real auctions in the browser.

The live check reads the chain from public RPCs, finds the auction's creation receipt by the same routes as the skill (a pasted transaction hash, Blockscout, or a log search), and runs the skill's own vetting code in Pyodide. It is read-only: no wallet and no transactions. A link such as `?chain=1&auction=0x…` runs a check on load.

## Files

- `index.html`, `styles.css`: the page.
- `flap.js`: the split-flap engine used by every animation.
- `board.js`: the hero bid board (an illustrative replay of eval and rehearsal scenes), the live Ethereum block in the header, and the scroll-triggered flips.
- `live.js`: the live auction check.
- `py/logic.py`: a copy of `packages/plugins/uniswap-cca/mcp-server/bid-tools/logic.py`. Refresh it after changing the skill:

  ```bash
  cp packages/plugins/uniswap-cca/mcp-server/bid-tools/logic.py hackathon/site/py/logic.py
  ```

- `vercel.json`: security headers and a content security policy that allows only the RPCs, Blockscout, Google Fonts and the Pyodide CDN.
- `PRODUCT.md`: product context for design work on the page.

## Run and Deploy

```bash
cd hackathon/site
python3 -m http.server 8765      # then open http://127.0.0.1:8765
vercel deploy --prod             # from this directory, after vercel login
```
