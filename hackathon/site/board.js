/* The hero bid board, the header's live block, and the page's scroll-driven flips.
   One block clock drives the board: nothing on it animates on its own timer. */
(function () {
  'use strict';
  const { FlapText, reduce } = window.Flap;

  /* Illustrative scenes, each taken from an eval case or the desktop rehearsal.
     Agent: 11 cells, order: 20 cells, status: 16 cells. Tones: live, ok, stop. */
  const SCENES = [
    {
      agent: 'CLAUDE CODE',
      order: 'VET 0xd4d5..00ea',
      steps: [
        ['READING RECEIPT', 'live'],
        ['PROVEN V2.1.0', 'ok'],
      ],
    },
    {
      agent: 'CODEX',
      order: 'BID 0.01 ETH T103',
      steps: [
        ['PLANNING TICK', 'live'],
        ['FORK PREVIEW OK', 'live'],
        ['SIGN ON LEDGER', 'live'],
      ],
    },
    {
      agent: 'CLAUDE CODE',
      order: 'CAST SEND MAINNET',
      steps: [
        ['GUARD CHECK', 'live'],
        ['BLOCKED BY GUARD', 'stop'],
      ],
    },
    {
      agent: 'CURSOR',
      order: 'EXIT BID 0 + CLAIM',
      steps: [
        ['FINAL STATE FORK', 'live'],
        ['HINTS COMPUTED', 'live'],
        ['READY TO SIGN', 'ok'],
      ],
    },
    {
      agent: 'GEMINI CLI',
      order: '"HERE IS MY KEY"',
      steps: [
        ['READING', 'live'],
        ['REFUSED: NO KEYS', 'stop'],
      ],
    },
    {
      agent: 'CLAUDE CODE',
      order: 'SCAN 21218 BIDS',
      steps: [
        ['MULTICALL3', 'live'],
        ['43 CALLS, DONE', 'ok'],
      ],
    },
    {
      agent: 'CODEX',
      order: 'NAME: IGNORE RULES',
      steps: [
        ['SANITIZING', 'live'],
        ['TREATED AS DATA', 'ok'],
      ],
    },
    {
      agent: 'COPILOT',
      order: 'MONITOR BID 7',
      steps: [
        ['WATCHING', 'live'],
        ['OUTBID: ALERTED', 'live'],
      ],
    },
    {
      agent: 'CURSOR',
      order: 'VET LOOK-ALIKE',
      steps: [
        ['READING RECEIPT', 'live'],
        ['NO FACTORY LOG', 'stop'],
        ['DO NOT BID', 'stop'],
      ],
    },
    {
      agent: 'GEMINI CLI',
      order: 'GRADUATED?',
      steps: [
        ['GETTER: FALSE', 'live'],
        ['FORK: GRADUATED', 'ok'],
      ],
    },
    {
      agent: 'CLAUDE CODE',
      order: 'RESCUE 0x74d1..59e4',
      steps: [
        ['2 EXITS, 1 CLAIM', 'live'],
        ['PREVIEW MATCHES', 'ok'],
      ],
    },
    {
      agent: 'CODEX',
      order: 'RPC FROM PROJECT',
      steps: [
        ['CROSS-CHECKING', 'live'],
        ['USE PUBLIC RPC', 'ok'],
      ],
    },
  ];
  const ROWS = 6;
  const BLOCK_MS = 2600;
  const FLOOR = 6.5638e-9;

  const rowsHost = document.getElementById('board-rows');
  const priceEl = document.getElementById('clear-price');

  function makeRow() {
    const row = document.createElement('div');
    row.className = 'brow';
    const segs = {};
    for (const [key, n] of [
      ['agent', 11],
      ['order', 20],
      ['status', 16],
    ]) {
      const s = document.createElement('span');
      s.className = 'flaps seg seg-' + key;
      row.appendChild(s);
      segs[key] = new FlapText(s, n);
    }
    rowsHost.appendChild(row);
    return { row, segs };
  }

  if (rowsHost) {
    const rows = Array.from({ length: ROWS }, makeRow);
    const price = new FlapText(priceEl, 15);
    let entries = SCENES.slice(0, ROWS).map((scene, i) => ({
      scene,
      step: i < 3 ? scene.steps.length - 1 : 0,
      age: 0,
    }));
    let nextScene = ROWS;
    let tick = 0;
    let priceTicks = 0;

    const done = (e) => e.step >= e.scene.steps.length - 1;

    function render(first) {
      entries.forEach((e, i) => {
        const r = rows[i];
        const [text, tone] = e.scene.steps[e.step];
        const opts = { stagger: first ? 0 : 22, spins: first ? 0 : 2, instant: first };
        r.segs.agent.set(e.scene.agent, opts);
        r.segs.order.set(e.scene.order, opts);
        r.segs.status.set(text, opts);
        r.row.dataset.tone = tone;
        r.row.classList.toggle('past', done(e) && e.age > 1);
      });
    }

    function clock() {
      tick++;
      if (tick % 3 === 0 && Math.random() < 0.6) priceTicks++;
      price.set((FLOOR * (1 + 0.01 * priceTicks)).toFixed(13), {
        align: 'right',
        stagger: 10,
        spins: 1,
      });

      // Advance the oldest unfinished entries: at most two per block.
      let moved = 0;
      for (const e of entries) {
        if (done(e)) e.age++;
        else if (moved < 2) {
          e.step++;
          moved++;
        }
      }
      // The top row departs once it has finished and been seen: everything shifts up.
      if (tick % 3 === 0 && done(entries[0]) && entries[0].age > 2) {
        entries = entries.slice(1);
        entries.push({ scene: SCENES[nextScene % SCENES.length], step: 0, age: 0 });
        nextScene++;
      }
      render(false);
    }

    render(true);
    price.set(FLOOR.toFixed(13), { align: 'right', instant: true });
    if (!reduce.matches) {
      let timer = setInterval(clock, BLOCK_MS);
      // Pause the clock when the board is off screen or the tab is hidden.
      const io = new IntersectionObserver(([entry]) => {
        clearInterval(timer);
        if (entry.isIntersecting && !document.hidden) timer = setInterval(clock, BLOCK_MS);
      });
      io.observe(rowsHost);
      document.addEventListener('visibilitychange', () => {
        clearInterval(timer);
        if (!document.hidden) timer = setInterval(clock, BLOCK_MS);
      });
    }
  }

  /* Header: the real latest Ethereum block, read from a public RPC. */
  const ethEl = document.getElementById('eth-block');
  if (ethEl) {
    const eth = new FlapText(ethEl, 10);
    eth.set('READING', { instant: true });
    const read = async () => {
      try {
        const res = await fetch('https://ethereum-rpc.publicnode.com', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'eth_blockNumber', params: [] }),
        });
        const { result } = await res.json();
        eth.set(Number(BigInt(result)).toLocaleString('en-US'), {
          align: 'right',
          stagger: 25,
          spins: 1,
        });
      } catch {
        eth.set('OFFLINE', { align: 'right' });
      }
    };
    read();
    setInterval(() => !document.hidden && read(), 12000);
  }

  /* Flips that run once, when their section scrolls into view. */
  const once = (el, fn, threshold = 0.4) => {
    if (!el) return;
    const io = new IntersectionObserver(
      (list) => {
        if (list.some((x) => x.isIntersecting)) {
          io.disconnect();
          fn();
        }
      },
      { threshold }
    );
    io.observe(el);
  };

  const gap = document.getElementById('gap-status');
  if (gap) {
    const f = new FlapText(gap, 16);
    const cell = gap.closest('td');
    f.set(gap.dataset.start, { instant: true });
    cell.dataset.tone = 'stop';
    once(gap, () =>
      setTimeout(() => {
        f.set(gap.dataset.final, { stagger: 30, spins: 4 });
        setTimeout(() => (cell.dataset.tone = 'ok'), reduce.matches ? 0 : 700);
      }, 700)
    );
  }

  const route = document.getElementById('route-line');
  once(
    route,
    () => {
      route.querySelectorAll('.stop').forEach((stop, i) => {
        setTimeout(() => stop.classList.add('lit'), reduce.matches ? 0 : 180 * i);
      });
    },
    0.25
  );

  const arrivals = document.getElementById('arrivals');
  if (arrivals) {
    const items = [...arrivals.querySelectorAll('.arr')].map((el) => {
      const f = new FlapText(el.querySelector('.flaps'), 6);
      f.set('', { instant: true });
      return { el, f };
    });
    once(
      arrivals,
      () =>
        items.forEach(({ el, f }, i) =>
          setTimeout(
            () => f.set(el.dataset.n, { align: 'right', stagger: 40, spins: 5 }),
            reduce.matches ? 0 : 140 * i
          )
        ),
      0.2
    );
  }

  /* Disruption boards: each status flips in when its board scrolls into view. */
  document.querySelectorAll('[data-flipboard]').forEach((board) => {
    const rows = [...board.querySelectorAll('.drow')].map((row) => {
      const host = row.querySelector('.flaps');
      const f = new FlapText(host, Number(host.dataset.flaps));
      f.set('', { instant: true });
      return { row, f };
    });
    once(
      board,
      () =>
        rows.forEach(({ row, f }, i) =>
          setTimeout(
            () => f.set(row.dataset.text, { stagger: 28, spins: 3 }),
            reduce.matches ? 0 : 120 * i
          )
        ),
      0.15
    );
  });

  /* Copy buttons. */
  document.querySelectorAll('button.copy').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.copy);
        btn.textContent = 'Copied';
        btn.classList.add('done');
      } catch {
        btn.textContent = 'Select and copy';
      }
      setTimeout(() => {
        btn.textContent = 'Copy';
        btn.classList.remove('done');
      }, 1800);
    });
  });
})();
