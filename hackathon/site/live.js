/* Live auction check. Reads the chain from public RPCs in the browser, proves the
   auction's provenance from its creation receipt (the skill's Step 3 routes), and runs
   the skill's own logic.py in Pyodide to vet it. Read-only: no wallet, no transactions. */
(function () {
  'use strict';
  const { FlapText, reduce } = window.Flap;

  const CHAINS = {
    1: {
      name: 'Ethereum',
      rpc: 'https://ethereum-rpc.publicnode.com',
      fallback: 'https://eth.drpc.org',
      blockscout: 'eth.blockscout.com',
      explorer: 'https://etherscan.io',
    },
    8453: {
      name: 'Base',
      rpc: 'https://base-rpc.publicnode.com',
      logRpc: 'https://base-rpc.publicnode.com',
      range: 50000,
      explorer: 'https://basescan.org',
    },
    130: {
      name: 'Unichain',
      rpc: 'https://unichain-rpc.publicnode.com',
      blockscout: 'unichain.blockscout.com',
      explorer: 'https://unichain.blockscout.com',
    },
    42161: {
      name: 'Arbitrum One',
      rpc: 'https://arb1.arbitrum.io/rpc',
      logRpc: 'https://arb1.arbitrum.io/rpc',
      range: 100000,
      explorer: 'https://arbiscan.io',
    },
    11155111: {
      name: 'Sepolia',
      rpc: 'https://ethereum-sepolia-rpc.publicnode.com',
      blockscout: 'eth-sepolia.blockscout.com',
      explorer: 'https://sepolia.etherscan.io',
    },
  };
  // Official CCA factories (same addresses on every chain), from logic.FACTORIES.
  const FACTORIES = [
    '0x000000001f26a0044baa66024e7b6599c61963f8',
    '0x00cca200bf124dbfa848937c553864f4b4ce0632',
    '0xcccccccae7503cac057829bf2811de42e16e0bd5',
    '0x0000ccadf55c911a2fbc0bb9d2942aa77c6faa1d',
  ];
  // keccak256("AuctionCreated(address,address,uint256,bytes)"), the same in every factory version.
  const AUCTION_CREATED = '0x7ede475fad18ccf0039f2b956c4d43a8b4ed0853de4daaa8ae25299f331ae3b9';
  const SEL = {
    startBlock: '0x48cd4cb1',
    clearingPrice: '0x32a0f2d7',
    currencyRaised: '0x998ba4fc',
    isGraduated: '0x9e5f2602',
    decimals: '0x313ce567',
    symbol: '0x95d89b41',
    balanceOf: '0x70a08231',
  };
  const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v0.29.0/full/';
  const ADDRESS = /^0x[0-9a-fA-F]{40}$/;
  const TXHASH = /^0x[0-9a-fA-F]{64}$/;
  const ZERO = '0x0000000000000000000000000000000000000000';
  const LOG_WINDOWS_BACK = 16;

  const $ = (id) => document.getElementById(id);
  const form = $('live-form');
  if (!form) return;

  /* ---------- RPC ---------- */
  let rpcId = 0;
  async function rpc(url, method, params, timeoutMs = 20000) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), timeoutMs);
    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ jsonrpc: '2.0', id: ++rpcId, method, params }),
        signal: ctl.signal,
      });
      if (!res.ok) throw new Error(`${new URL(url).host} answered HTTP ${res.status}`);
      const body = await res.json();
      if (body.error) throw new Error(body.error.message || 'RPC error');
      return body.result;
    } catch (e) {
      if (e.name === 'AbortError')
        throw new Error(`${new URL(url).host} did not answer in ${timeoutMs / 1000} s`);
      throw e;
    } finally {
      clearTimeout(t);
    }
  }
  const call = (url, to, data) => rpc(url, 'eth_call', [{ to, data }, 'latest']);
  const word = (addr) => '0x' + addr.toLowerCase().slice(2).padStart(64, '0');
  const big = (hex) => (hex && hex !== '0x' ? BigInt(hex) : 0n);
  const hex = (n) => '0x' + BigInt(n).toString(16);

  /* ---------- Pyodide: the skill's own logic.py ---------- */
  const PY_HELPERS = `
import json, sys
sys.path.insert(0, "/home/pyodide")
import logic
from fractions import Fraction

def site_decode(auction, log_json):
    log = json.loads(log_json)
    d = logic.decode_auction_created(log["emitter"], log["topics"], log["data"])
    if d["auction"] != auction.lower():
        raise ValueError("this AuctionCreated log is for a different auction")
    p = d["parameters"]
    return json.dumps({"token": d["token"], "currency": p["currency"], "version": d["factory_version"],
                       "required": str(p["requiredCurrencyRaised"]), "end": p["endBlock"]})

def site_vet(auction, log_json, live_json, extra_json):
    log = json.loads(log_json) if log_json else None
    raw = json.loads(live_json)
    x = json.loads(extra_json)
    live = {k: int(raw[k]) for k in ("chain_id", "current_block", "token_decimals", "currency_decimals",
                                      "currency_raised", "auction_token_balance") if raw.get(k) is not None}
    for k in ("token_flags", "currency_flags"):
        if raw.get(k):
            live[k] = list(raw[k])
    if x.get("ts_new") is not None:
        live["seconds_per_block"] = logic.measure_block_time(int(x["ts_new"]), int(x["ts_old"]), int(x["span"]))
    r = logic.vet_auction_from_log(auction, log, live)
    out = {"verdict": r["verdict"], "checks": r["checks"], "facts": r["facts"]}
    if log is not None:
        td, cd = live["token_decimals"], live["currency_decimals"]
        if x.get("clearing_price"):
            out["clearing"] = logic.format_decimal(logic.q96_to_price(int(x["clearing_price"]), td, cd))
        out["raised"] = logic.format_decimal(Fraction(live.get("currency_raised", 0), 10 ** cd))
        out["required"] = logic.format_decimal(Fraction(int(x["required"]), 10 ** cd))
        for key in ("symbol", "currency_symbol"):
            if x.get(key + "_raw"):
                try:
                    out[key] = logic.decode_token_text(x[key + "_raw"])
                except ValueError:
                    out[key] = {"display": "", "flags": ["unreadable"]}
    return json.dumps(out, default=str)
`;
  let pyPromise = null;
  function loadPy() {
    if (pyPromise) return pyPromise;
    pyPromise = (async () => {
      if (!window.loadPyodide) {
        await new Promise((ok, fail) => {
          const s = document.createElement('script');
          s.src = PYODIDE + 'pyodide.js';
          s.crossOrigin = 'anonymous';
          s.onload = ok;
          s.onerror = () => fail(new Error('could not load Pyodide from cdn.jsdelivr.net'));
          document.head.appendChild(s);
        });
      }
      const py = await window.loadPyodide({ indexURL: PYODIDE });
      const src = await (await fetch('py/logic.py')).text();
      py.FS.writeFile('/home/pyodide/logic.py', src);
      py.runPython(PY_HELPERS);
      return py;
    })();
    pyPromise.catch(() => (pyPromise = null));
    return pyPromise;
  }
  const pyCall = async (name, ...args) => JSON.parse((await loadPy()).globals.get(name)(...args));

  // Warm the vetting code up once the live section is near, so the first check is quick.
  new IntersectionObserver(
    (list, io) => {
      if (list.some((x) => x.isIntersecting)) {
        io.disconnect();
        (window.requestIdleCallback || setTimeout)(() => loadPy().catch(() => {}));
      }
    },
    { rootMargin: '400px' }
  ).observe($('live'));

  /* ---------- Proof board ---------- */
  const STEPS = [
    ['code', 'CONTRACT CODE'],
    ['tx', 'CREATION TX'],
    ['log', 'FACTORY LOG'],
    ['state', 'LIVE STATE'],
    ['py', 'SKILL CODE'],
    ['vet', 'VETTING'],
  ];
  const stepsHost = $('steps');
  const stepsText = $('steps-text');
  const steps = {};
  for (const [key, label] of STEPS) {
    const row = document.createElement('div');
    row.className = 'brow srow';
    const a = document.createElement('span');
    a.className = 'flaps seg seg-label';
    const b = document.createElement('span');
    b.className = 'flaps seg seg-status';
    row.append(a, b);
    stepsHost.appendChild(row);
    const fa = new FlapText(a, 14);
    const fb = new FlapText(b, 16);
    fa.set(label, { instant: true });
    fb.set('WAITING', { instant: true });
    steps[key] = { row, fb, label };
  }
  const via = new FlapText($('via'), 12);
  function step(key, text, tone) {
    const s = steps[key];
    s.fb.set(text, { stagger: 16, spins: 2 });
    s.row.dataset.tone = tone || 'live';
    const li = document.createElement('li');
    li.textContent = `${s.label.toLowerCase()}: ${text.toLowerCase()}`;
    stepsText.appendChild(li);
  }
  function resetSteps() {
    for (const [key] of STEPS) {
      steps[key].fb.set('WAITING', { instant: true });
      steps[key].row.dataset.tone = '';
    }
    via.set('', { instant: true });
    stepsText.textContent = '';
  }

  /* ---------- Creation transaction routes (SKILL.md Step 3) ---------- */
  async function fromBlockscout(chain, auction) {
    const res = await fetch(`https://${chain.blockscout}/api/v2/addresses/${auction}`);
    if (!res.ok) throw new Error(`Blockscout answered HTTP ${res.status}`);
    const hash = (await res.json()).creation_transaction_hash;
    // The explorer is a third party: its answer is only a hint, proven below by the receipt.
    return typeof hash === 'string' && TXHASH.test(hash) ? hash : null;
  }

  async function fromLogSearch(chain, auction) {
    const start = Number(big(await call(chain.rpc, auction, SEL.startBlock)));
    const latest = Number(big(await rpc(chain.logRpc, 'eth_blockNumber', [])));
    const R = chain.range;
    const end0 = Math.min(start, latest);
    const windows = [[end0 - R + 1, end0]];
    if (start < latest) windows.push([start + 1, Math.min(start + R, latest)]);
    for (let k = 1; k <= LOG_WINDOWS_BACK; k++)
      windows.push([end0 - (k + 1) * R + 1, end0 - k * R]);
    for (let i = 0; i < windows.length; i++) {
      const [from, to] = windows[i];
      if (to < 0) break;
      step('tx', `WINDOW ${i + 1} OF ${windows.length}`);
      const logs = await rpc(
        chain.logRpc,
        'eth_getLogs',
        [
          {
            fromBlock: hex(Math.max(from, 0)),
            toBlock: hex(to),
            address: FACTORIES,
            topics: [AUCTION_CREATED, word(auction)],
          },
        ],
        30000
      );
      if (logs && logs.length) return logs[0].transactionHash;
    }
    return null;
  }

  /* ---------- Rendering ---------- */
  const LABELS = {
    provenance: 'Provenance',
    token: 'Token',
    token_source: 'Token source',
    token_decimals: 'Token decimals',
    currency: 'Currency',
    timing: 'Timing',
    claim_delay: 'Claim delay',
    funding: 'Funding',
    supply: 'Supply',
    price_params: 'Price rules',
    tick_spacing: 'Tick spacing',
    floor_price: 'Floor price',
    graduation: 'Graduation',
    schedule: 'Supply schedule',
    final_block: 'Final block',
    validation_hook: 'Validation hook',
  };
  const VERDICT = {
    pass: ['PASS: NO RED FLAGS', 'ok', 'Every check passed or is information only.'],
    warn: ['WARN: READ FIRST', 'live', 'Nothing fatal, but read each warning before bidding.'],
    fail: [
      'FAIL: DO NOT BID',
      'stop',
      'At least one check failed. The skill will not plan a bid here.',
    ],
  };
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const link = (href, text) => {
    const a = el('a', null, text);
    a.href = href;
    a.rel = 'noopener';
    a.target = '_blank';
    return a;
  };
  const short = (a) => a.slice(0, 6) + '…' + a.slice(-4);

  let verdictFlap = null;
  function renderResult(r, ctx) {
    const result = $('result');
    result.hidden = false;
    const [vtext, tone, vline] = VERDICT[r.verdict];
    const verdict = $('verdict');
    verdict.textContent = '';
    verdict.dataset.tone = tone;
    const flaps = el('span', 'flaps big');
    flaps.setAttribute('aria-hidden', 'true');
    verdict.append(flaps, el('p', 'verdict-line', vline));
    verdict.setAttribute('aria-label', `${vtext}. ${vline}`);
    verdictFlap = new FlapText(flaps, 18);
    verdictFlap.set(vtext, { stagger: 30, spins: 3 });

    const facts = $('facts');
    facts.textContent = '';
    const fact = (k, v) => {
      const row = el('div', 'fact');
      row.append(el('dt', null, k));
      const dd = el('dd');
      if (v instanceof Node) dd.appendChild(v);
      else dd.textContent = v;
      row.appendChild(dd);
      facts.appendChild(row);
    };
    const f = r.facts || {};
    const cur =
      ctx.currency === ZERO
        ? 'ETH'
        : (r.currency_symbol && r.currency_symbol.display) || 'currency';
    fact('Chain', ctx.chain.name);
    if (f.factory_version) {
      const span = el('span', null, `Official ${f.factory_version} factory ·\u00a0`);
      span.appendChild(link(`${ctx.chain.explorer}/tx/${ctx.tx}`, 'creation tx'));
      fact('Created by', span);
    }
    if (ctx.token) {
      const span = el('span');
      const sym = r.symbol && r.symbol.display ? r.symbol.display : 'token';
      span.append(
        el('b', null, sym),
        document.createTextNode(' ·\u00a0'),
        link(`${ctx.chain.explorer}/address/${ctx.token}`, short(ctx.token))
      );
      if (r.symbol && r.symbol.flags && r.symbol.flags.length)
        span.append(el('span', 'flagged', ` (${r.symbol.flags.join(', ')})`));
      fact('Token', span);
    }
    fact('Pays in', cur);
    if (f.floor_price) fact('Floor price', `${f.floor_price} ${cur} per token`);
    if (r.clearing) fact('Clearing price', `${r.clearing} ${cur} per token`);
    if (r.raised != null)
      fact(
        'Raised',
        r.required === '0'
          ? `${r.raised} ${cur}, with no minimum to graduate`
          : `${r.raised} of ${r.required} ${cur} needed to graduate`
      );
    if (f.graduation_progress) fact('Graduation progress', f.graduation_progress);
    if (ctx.graduated != null) fact('isGraduated()', ctx.graduated ? 'true' : 'false');
    if (f.final_block_share) fact('Final block', `${f.final_block_share} of supply`);
    if (f.claim_delay) fact('Claim delay', f.claim_delay);
    if (f.seconds_per_block)
      fact('Block time', `${f.seconds_per_block} s, measured over 1,000 blocks`);

    const checks = $('checks');
    checks.textContent = '';
    for (const c of r.checks) {
      const li = el('li', 'check');
      li.dataset.status = c.status;
      li.append(
        el(
          'span',
          'tag tag-' + { pass: 'ok', info: 'info', warn: 'live', fail: 'stop' }[c.status],
          c.status
        )
      );
      const body = el('div');
      body.append(el('b', null, LABELS[c.id] || c.id), el('p', null, c.message));
      li.appendChild(body);
      checks.appendChild(li);
    }

    const note = $('result-note');
    note.textContent = '';
    if (ctx.ended) {
      note.textContent =
        'This auction has ended, so the vetting fails by design: there is nothing left to bid on. For an ended auction the skill plans exits and claims instead. ';
    }
    if (ctx.ended && ctx.graduated === false) {
      note.textContent +=
        'isGraduated() reads false, but after the end block this getter can be stale until the final checkpoint is recorded. ' +
        'Before planning any exit, the skill records that checkpoint on a local fork and reads the real answer.';
    }
    if (!reduce.matches)
      result.animate(
        [
          { opacity: 0, transform: 'translateY(12px)' },
          { opacity: 1, transform: 'none' },
        ],
        { duration: 500, easing: 'cubic-bezier(.16,1,.3,1)' }
      );
  }

  /* ---------- The check ---------- */
  const errorEl = $('form-error');
  const runBtn = $('run');
  let running = false;

  async function check(chainId, auction, txGiven) {
    const chain = CHAINS[chainId];
    const ctx = { chain };
    $('live-out').hidden = false;
    $('result').hidden = true;
    resetSteps();

    // 1. Contract code on this chain.
    step('code', 'READING');
    const py = loadPy();
    step('py', 'LOADING', 'live');
    py.then(() => step('py', 'LOGIC.PY READY', 'ok')).catch(() => step('py', 'FAILED', 'stop'));
    const gotChain = Number(big(await rpc(chain.rpc, 'eth_chainId', [])));
    if (gotChain !== Number(chainId))
      throw new Error(`the RPC reports chain ${gotChain}, not ${chain.name}`);
    const code = await rpc(chain.rpc, 'eth_getCode', [auction, 'latest']);
    if (!code || code === '0x') {
      step('code', 'NO CONTRACT', 'stop');
      throw new Error(
        `there is no contract at this address on ${chain.name}. Check the chain and the address.`
      );
    }
    step('code', 'FOUND', 'ok');

    // 2. Creation transaction: user, explorer hint, or log search.
    step('tx', 'SEARCHING');
    let tx = null;
    if (txGiven) {
      tx = txGiven;
      via.set('YOUR TX HASH');
    } else if (chain.blockscout) {
      via.set('BLOCKSCOUT');
      tx = await fromBlockscout(chain, auction);
    } else if (chain.logRpc) {
      via.set('LOG SEARCH');
      tx = await fromLogSearch(chain, auction);
    }
    if (!tx) {
      step('tx', 'NOT FOUND', 'stop');
      throw new Error(
        'the lookup could not find the creation transaction. Paste it into the optional field (from a block explorer) and check again.'
      );
    }
    ctx.tx = tx;
    step('tx', short(tx), 'ok');

    // 3. Prove it with the receipt: the log must come from an official factory and name this auction.
    step('log', 'READING RECEIPT');
    // Public load balancers sometimes answer null for an old receipt: retry, then try a second RPC.
    let receipt = null;
    for (const url of [chain.rpc, chain.rpc, chain.fallback || chain.rpc, chain.rpc]) {
      receipt = await rpc(url, 'eth_getTransactionReceipt', [tx]).catch(() => null);
      if (receipt) break;
      await new Promise((r) => setTimeout(r, 700));
    }
    if (!receipt) {
      step('log', 'NO RECEIPT', 'stop');
      throw new Error(
        `no receipt for that transaction on ${chain.name}. If you pasted it, check the chain; otherwise try again in a moment.`
      );
    }
    const found = (receipt.logs || []).find(
      (l) =>
        FACTORIES.includes(String(l.address).toLowerCase()) &&
        l.topics &&
        l.topics.length === 3 &&
        String(l.topics[0]).toLowerCase() === AUCTION_CREATED &&
        String(l.topics[1]).toLowerCase() === word(auction)
    );
    const log = found ? { emitter: found.address, topics: found.topics, data: found.data } : null;
    await py;
    if (!log) {
      step('log', 'NOT OFFICIAL', 'stop');
      step('state', 'SKIPPED', '');
      step('vet', 'DONE', 'stop');
      const r = await pyCall('site_vet', auction, '', '{}', '{}');
      renderResult(r, ctx);
      return;
    }
    const d = await pyCall('site_decode', auction, JSON.stringify(log));
    step('log', 'PROVEN ' + d.version.toUpperCase(), 'ok');
    Object.assign(ctx, { token: d.token, currency: d.currency.toLowerCase() });

    // 4. Live state, read now.
    step('state', 'READING');
    const native = ctx.currency === ZERO;
    const optional = (p) => p.catch(() => null);
    const latestHex = await rpc(chain.rpc, 'eth_blockNumber', []);
    const latest = Number(big(latestHex));
    const [
      newer,
      older,
      tokenCode,
      tokenDec,
      symbolRaw,
      balance,
      curCode,
      curDec,
      curSymbol,
      raised,
      clearing,
      graduated,
    ] = await Promise.all([
      rpc(chain.rpc, 'eth_getBlockByNumber', [latestHex, false]),
      rpc(chain.rpc, 'eth_getBlockByNumber', [hex(latest - 1000), false]),
      rpc(chain.rpc, 'eth_getCode', [d.token, 'latest']),
      optional(call(chain.rpc, d.token, SEL.decimals)),
      optional(call(chain.rpc, d.token, SEL.symbol)),
      optional(call(chain.rpc, d.token, SEL.balanceOf + word(auction).slice(2))),
      native ? null : rpc(chain.rpc, 'eth_getCode', [d.currency, 'latest']),
      native ? null : optional(call(chain.rpc, d.currency, SEL.decimals)),
      native ? null : optional(call(chain.rpc, d.currency, SEL.symbol)),
      optional(call(chain.rpc, auction, SEL.currencyRaised)),
      optional(call(chain.rpc, auction, SEL.clearingPrice)),
      optional(call(chain.rpc, auction, SEL.isGraduated)),
    ]);
    const tokenFlags = !tokenCode || tokenCode === '0x' ? ['no_code'] : [];
    const currencyFlags = !native && (!curCode || curCode === '0x') ? ['no_code'] : [];
    const live = {
      chain_id: String(chainId),
      current_block: String(latest),
      token_decimals: String(tokenDec ? big(tokenDec) : 18n),
      currency_decimals: String(native ? 18n : curDec ? big(curDec) : 18n),
      token_flags: tokenFlags,
      currency_flags: currencyFlags,
    };
    if (raised) live.currency_raised = String(big(raised));
    if (balance) live.auction_token_balance = String(big(balance));
    const extra = {
      ts_new: String(big(newer.timestamp)),
      ts_old: String(big(older.timestamp)),
      span: '1000',
      required: d.required,
      clearing_price: clearing ? String(big(clearing)) : null,
      symbol_raw: symbolRaw,
      currency_symbol_raw: curSymbol,
    };
    ctx.graduated = graduated ? big(graduated) === 1n : null;
    ctx.ended = latest >= d.end;
    step('state', `BLOCK ${latest}`, 'ok');

    // 5. The skill's vetting code decides.
    step('vet', 'RUNNING');
    const r = await pyCall(
      'site_vet',
      auction,
      JSON.stringify(log),
      JSON.stringify(live),
      JSON.stringify(extra)
    );
    step('vet', 'DONE', { pass: 'ok', warn: 'live', fail: 'stop' }[r.verdict]);
    renderResult(r, ctx);
  }

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    if (running) return;
    errorEl.textContent = '';
    const chainId = $('chain').value;
    const auction = $('auction').value.trim();
    const tx = $('txhash').value.trim();
    if (!ADDRESS.test(auction)) {
      errorEl.textContent = 'Enter the auction address: 0x followed by 40 hex characters.';
      $('auction').focus();
      return;
    }
    if (tx && !TXHASH.test(tx)) {
      errorEl.textContent =
        'The creation transaction must be 0x followed by 64 hex characters, or left empty.';
      $('txhash').focus();
      return;
    }
    running = true;
    runBtn.disabled = true;
    runBtn.setAttribute('aria-busy', 'true');
    try {
      await check(chainId, auction.toLowerCase(), tx || null);
    } catch (e) {
      errorEl.textContent = `Stopped: ${e.message}`;
    } finally {
      running = false;
      runBtn.disabled = false;
      runBtn.removeAttribute('aria-busy');
    }
  });

  // Shareable checks: ?chain=1&auction=0x… (and optionally &tx=0x…) runs on load.
  const qs = new URLSearchParams(location.search);
  if (CHAINS[qs.get('chain')] && ADDRESS.test(qs.get('auction') || '')) {
    $('chain').value = qs.get('chain');
    $('auction').value = qs.get('auction');
    if (TXHASH.test(qs.get('tx') || '')) $('txhash').value = qs.get('tx');
    if (location.hash === '#live') $('live').scrollIntoView();
    form.requestSubmit();
  }
  form.addEventListener('submit', () => {
    const p = new URLSearchParams({ chain: $('chain').value, auction: $('auction').value.trim() });
    if ($('txhash').value.trim()) p.set('tx', $('txhash').value.trim());
    if (ADDRESS.test(p.get('auction'))) history.replaceState(null, '', `?${p}#live`);
  });

  document.querySelectorAll('button.demo').forEach((b) =>
    b.addEventListener('click', () => {
      $('chain').value = b.dataset.chain;
      $('auction').value = b.dataset.auction;
      $('txhash').value = '';
      document.querySelectorAll('button.demo').forEach((x) => x.removeAttribute('aria-pressed'));
      b.setAttribute('aria-pressed', 'true');
      form.requestSubmit();
    })
  );
})();
