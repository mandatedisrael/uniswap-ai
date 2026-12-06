/* Split-flap engine. One mechanism for every moving character on the page.
   A cell holds four halves: the static top and bottom, and two leaves that fall.
   Flipping from A to B: the top shows B, the bottom still shows A; the upper leaf
   (showing A) falls away, then the lower leaf (showing B) lands over the bottom. */
(function () {
  'use strict';

  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  const DRUM = ' ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,:/-+#';
  const FLIP_MS = 110;

  function half(cls) {
    const el = document.createElement('span');
    el.className = 'h ' + cls;
    const i = document.createElement('i');
    el.appendChild(i);
    return el;
  }

  class Cell {
    constructor(host) {
      this.el = document.createElement('span');
      this.el.className = 'cell';
      this.top = half('top');
      this.bottom = half('bottom');
      this.leafTop = half('top leaf');
      this.leafBottom = half('bottom leaf');
      this.el.append(this.top, this.bottom, this.leafTop, this.leafBottom);
      this.ch = ' ';
      this.queue = [];
      this.busy = false;
      this.anims = [];
      this.paint(' ');
      host.appendChild(this.el);
    }

    paint(ch) {
      for (const h of [this.top, this.bottom, this.leafTop, this.leafBottom])
        h.firstChild.textContent = ch;
      this.leafTop.style.transform = 'rotateX(-90deg)';
      this.leafBottom.style.transform = 'rotateX(0deg)';
      this.ch = ch;
    }

    /* Flip to ch, passing through a few drum characters first, like a real unit. */
    set(ch, { spins = 2, instant = false } = {}) {
      ch = ch || ' ';
      if (instant || reduce.matches) {
        this.queue = [];
        for (const a of this.anims) a.cancel();
        this.paint(ch);
        return;
      }
      const last = this.queue.length ? this.queue[this.queue.length - 1] : this.ch;
      if (last === ch) return;
      for (let s = 0; s < spins; s++)
        this.queue.push(DRUM[1 + Math.floor(Math.random() * (DRUM.length - 1))]);
      this.queue.push(ch);
      if (!this.busy) this.next();
    }

    next() {
      const to = this.queue.shift();
      if (to === undefined) {
        this.busy = false;
        return;
      }
      this.busy = true;
      const from = this.ch;
      for (const a of this.anims) a.cancel();
      this.top.firstChild.textContent = to;
      this.bottom.firstChild.textContent = from;
      this.leafTop.firstChild.textContent = from;
      this.leafBottom.firstChild.textContent = to;
      const fall = this.leafTop.animate(
        [{ transform: 'rotateX(0deg)' }, { transform: 'rotateX(-90deg)' }],
        { duration: FLIP_MS / 2, easing: 'cubic-bezier(.55,0,1,.45)', fill: 'forwards' }
      );
      const land = this.leafBottom.animate(
        [{ transform: 'rotateX(90deg)' }, { transform: 'rotateX(0deg)' }],
        {
          duration: FLIP_MS / 2,
          delay: FLIP_MS / 2,
          easing: 'cubic-bezier(.16,1,.3,1)',
          fill: 'forwards',
        }
      );
      this.anims = [fall, land];
      this.ch = to;
      land.onfinish = () => {
        this.bottom.firstChild.textContent = to;
        this.next();
      };
    }
  }

  /* A row of cells mounted in an element with data-flaps="N". */
  class FlapText {
    constructor(host, n) {
      this.host = host;
      this.n = n || Number(host.dataset.flaps) || 8;
      this.cells = [];
      host.textContent = '';
      for (let i = 0; i < this.n; i++) this.cells.push(new Cell(host));
      this.value = '';
    }

    /* align: 'left' or 'right'. stagger: ms between neighbouring cells. */
    set(text, { align = 'left', stagger = 18, spins = 2, instant = false } = {}) {
      text = String(text == null ? '' : text);
      if (text.length > this.n) text = text.slice(0, this.n - 1) + '.';
      const padded = align === 'right' ? text.padStart(this.n) : text.padEnd(this.n);
      this.value = text;
      this.host.setAttribute('aria-label', text.trim());
      this.cells.forEach((cell, i) => {
        const go = () => cell.set(padded[i], { spins, instant });
        if (instant || reduce.matches || !stagger) go();
        else setTimeout(go, i * stagger);
      });
    }
  }

  window.Flap = { Cell, FlapText, reduce };
})();
