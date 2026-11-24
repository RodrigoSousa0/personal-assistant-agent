/* Hyaline runtime: motion presets, glass tier detection and the few behaviours the
   CSS cannot express. Classic script, no imports. Uses window.Motion (motion 14)
   and window.anime (anime.js 4) when they are present and degrades to CSS when not. */
(function (w, d) {
  'use strict';

  var mq = function (q) { return !!(w.matchMedia && w.matchMedia(q).matches); };

  var H = {
    version: '4.0.0',

    /* Durations in seconds (Motion) — the same steps as the dur-* tokens. */
    dur: { instant: 0.1, fast: 0.15, base: 0.2, slow: 0.3, scene: 0.6, stagger: 0.04 },

    /* Cubic beziers — the same curves as the ease-* tokens. */
    ease: { out: [0.16, 1, 0.3, 1], in: [0.7, 0, 0.84, 0], inOut: [0.65, 0, 0.35, 1] },

    /* The three springs. Pass straight to Motion as a transition. */
    spring: {
      snap:   { type: 'spring', visualDuration: 0.15, bounce: 0 },
      settle: { type: 'spring', visualDuration: 0.2,  bounce: 0 },
      carry:  { type: 'spring', visualDuration: 0.3,  bounce: 0.18 }
    },

    /* The same three springs as an anime.js ease. */
    animeSpring: function (name) {
      var s = H.spring[name] || H.spring.settle;
      if (!w.anime || !w.anime.spring) return 'out(4)';
      return w.anime.spring({ duration: s.visualDuration * 1000, bounce: s.bounce });
    },

    reduced: function () { return mq('(prefers-reduced-motion: reduce)'); },

    /* solid | frost | refract — written to <html data-glass-tier>. */
    tier: function () {
      var el = d.documentElement, forced = el.getAttribute('data-glass-tier');
      if (forced) return forced;
      var css = w.CSS && w.CSS.supports;
      var frost = css && (w.CSS.supports('backdrop-filter', 'blur(1px)') || w.CSS.supports('-webkit-backdrop-filter', 'blur(1px)'));
      var t = 'solid';
      if (frost && !mq('(prefers-reduced-transparency: reduce)') && !mq('(forced-colors: active)')) t = 'frost';
      el.setAttribute('data-glass-tier', t);
      return t;
    },

    /* Opt in to tier 2. SVG filters inside backdrop-filter only render in Chromium,
       so this checks the engine, not @supports. Call once, for hero pieces only. */
    refract: function (scale) {
      var ua = (w.navigator && w.navigator.userAgentData) || null;
      var chromium = ua ? ua.brands.some(function (b) { return /Chromium/i.test(b.brand); }) : !!w.chrome;
      if (!chromium || H.tier() === 'solid') return false;
      if (!d.getElementById('hy-refract')) {
        var ns = 'http://www.w3.org/2000/svg', svg = d.createElementNS(ns, 'svg');
        svg.setAttribute('width', '0'); svg.setAttribute('height', '0'); svg.setAttribute('aria-hidden', 'true');
        svg.style.position = 'absolute';
        svg.innerHTML = '<filter id="hy-refract" x="-10%" y="-10%" width="120%" height="120%" color-interpolation-filters="sRGB">' +
          '<feTurbulence type="fractalNoise" baseFrequency="0.008 0.012" numOctaves="2" seed="7" result="n"/>' +
          '<feDisplacementMap in="SourceGraphic" in2="n" scale="' + (scale || 36) + '" xChannelSelector="R" yChannelSelector="G"/></filter>';
        d.body.appendChild(svg);
      }
      d.documentElement.setAttribute('data-glass-tier', 'refract');
      return true;
    },

    /* Materialise: the system's one entrance. Opacity + 8px rise + 2% scale. */
    materialise: function (target, opts) {
      opts = opts || {};
      if (!w.Motion) return null;
      var from = H.reduced() ? { opacity: [0, 1] } : { opacity: [0, 1], y: [8, 0], scale: [0.98, 1] };
      return w.Motion.animate(target, from, {
        duration: opts.duration || H.dur.slow, ease: H.ease.out,
        delay: opts.stagger ? w.Motion.stagger(H.dur.stagger, { startDelay: opts.delay || 0 }) : (opts.delay || 0)
      });
    },

    /* Dissolve: the exit. Faster than the entrance, no travel. */
    dissolve: function (target, opts) {
      opts = opts || {};
      if (!w.Motion) return null;
      var to = H.reduced() ? { opacity: 0 } : { opacity: 0, scale: 0.98 };
      return w.Motion.animate(target, to, { duration: opts.duration || H.dur.fast, ease: H.ease.in });
    },

    /* Segmented control: moves the thumb and keeps aria state. */
    segmented: function (root, onChange) {
      var items = [].slice.call(root.querySelectorAll('.hy-seg__item'));
      root.style.setProperty('--hy-count', items.length);
      var attr = root.getAttribute('role') === 'radiogroup' ? 'aria-checked' : 'aria-selected';
      function select(i, focus) {
        items.forEach(function (el, n) { el.setAttribute(attr, n === i ? 'true' : 'false'); el.tabIndex = n === i ? 0 : -1; });
        root.style.setProperty('--hy-index', i);
        if (focus) items[i].focus();
        if (onChange) onChange(i, items[i]);
      }
      items.forEach(function (el, i) {
        el.addEventListener('click', function () { select(i); });
        el.addEventListener('keydown', function (e) {
          if (e.key === 'ArrowRight' || e.key === 'ArrowDown') { e.preventDefault(); select((i + 1) % items.length, true); }
          if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') { e.preventDefault(); select((i - 1 + items.length) % items.length, true); }
        });
      });
      var start = items.findIndex(function (el) { return el.getAttribute(attr) === 'true'; });
      select(start < 0 ? 0 : start);
      return { select: select };
    },

    /* Switch: toggles aria-checked on a button[role=switch]. */
    toggle: function (el, onChange) {
      el.addEventListener('click', function () {
        var on = el.getAttribute('aria-checked') !== 'true';
        el.setAttribute('aria-checked', on ? 'true' : 'false');
        if (onChange) onChange(on);
      });
    },

    /* Spotlight: feeds the pointer position to every .hy-spot inside root. */
    spotlight: function (root) {
      [].forEach.call((root || d).querySelectorAll('.hy-spot'), function (el) {
        el.addEventListener('pointermove', function (e) {
          var r = el.getBoundingClientRect();
          el.style.setProperty('--hy-mx', (e.clientX - r.left) + 'px');
          el.style.setProperty('--hy-my', (e.clientY - r.top) + 'px');
        });
      });
    },

    /* Slider: keeps the filled part of an input[type=range].hy-slider in step with its value. */
    slider: function (el, onInput) {
      function sync() {
        var min = +el.min || 0, max = +el.max || 100;
        el.style.setProperty('--hy-value', (el.value - min) / (max - min));
        if (onInput) onInput(+el.value);
      }
      el.addEventListener('input', sync); sync();
    },

    /* Tabs: moves the underline, keeps aria-selected, shows the matching panel. */
    tabs: function (root, onChange) {
      var tabs = [].slice.call(root.querySelectorAll('.hy-tabs__tab')), bar = root.querySelector('.hy-tabs__bar');
      function select(i, focus) {
        tabs.forEach(function (t, n) {
          t.setAttribute('aria-selected', n === i ? 'true' : 'false'); t.tabIndex = n === i ? 0 : -1;
          var panel = t.getAttribute('aria-controls') && d.getElementById(t.getAttribute('aria-controls'));
          if (panel) panel.hidden = n !== i;
        });
        if (bar) { root.style.setProperty('--hy-x', tabs[i].offsetLeft + 'px'); root.style.setProperty('--hy-w', tabs[i].offsetWidth); }
        if (focus) tabs[i].focus();
        if (onChange) onChange(i, tabs[i]);
      }
      tabs.forEach(function (t, i) {
        t.addEventListener('click', function () { select(i); });
        t.addEventListener('keydown', function (e) {
          if (e.key === 'ArrowRight') { e.preventDefault(); select((i + 1) % tabs.length, true); }
          if (e.key === 'ArrowLeft') { e.preventDefault(); select((i - 1 + tabs.length) % tabs.length, true); }
        });
      });
      var start = tabs.findIndex(function (t) { return t.getAttribute('aria-selected') === 'true'; });
      select(start < 0 ? 0 : start);
      return { select: select };
    },

    /* Indicator: a pill that travels between equal-width nav items on the settle spring. */
    indicator: function (root) {
      var items = [].slice.call(root.querySelectorAll('.hy-nav__item')), pill = root.querySelector('.hy-ind__pill');
      root.style.setProperty('--hy-count', items.length);
      function go(i, animate) {
        items.forEach(function (el, n) { if (n === i) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current'); });
        var x = pill.offsetWidth * i;
        if (animate && w.Motion && !H.reduced()) w.Motion.animate(pill, { x: x }, H.spring.settle);
        else pill.style.transform = 'translateX(' + x + 'px)';
      }
      items.forEach(function (el, i) { el.addEventListener('click', function (e) { e.preventDefault(); go(i, true); }); });
      var start = items.findIndex(function (el) { return el.getAttribute('aria-current') === 'page'; });
      go(start < 0 ? 0 : start, false);
      return { go: go };
    },

    /* Command palette: filters items as you type and moves the selection with the arrow keys. */
    command: function (root) {
      var input = root.querySelector('input'), items = [].slice.call(root.querySelectorAll('.hy-cmd__item')), sel = 0;
      function visible() { return items.filter(function (el) { return !el.hidden; }); }
      function mark(i) {
        var v = visible(); if (!v.length) return;
        sel = (i + v.length) % v.length;
        items.forEach(function (el) { el.setAttribute('aria-selected', el === v[sel] ? 'true' : 'false'); });
      }
      input.addEventListener('input', function () {
        var q = input.value.trim().toLowerCase();
        items.forEach(function (el) { el.hidden = !!q && el.textContent.toLowerCase().indexOf(q) < 0; });
        [].forEach.call(root.querySelectorAll('.hy-cmd__group'), function (g) {
          var n = g.nextElementSibling, any = false;
          while (n && !n.classList.contains('hy-cmd__group')) { if (!n.hidden) any = true; n = n.nextElementSibling; }
          g.hidden = !any;
        });
        mark(0);
      });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'ArrowDown') { e.preventDefault(); mark(sel + 1); }
        if (e.key === 'ArrowUp') { e.preventDefault(); mark(sel - 1); }
      });
      mark(0);
    },

    /* Hold to confirm: fills while pressed, drains on early release, fires once full. */
    hold: function (el, ms, onDone) {
      ms = ms || 1200; var t0 = 0, raf = 0, done = false, label = el.querySelector('[data-label]'), idle = label ? label.textContent : '';
      function set(v) { el.style.setProperty('--hy-hold', v); }
      function tick(now) {
        var p = Math.min(1, (now - t0) / ms); set(p);
        if (p >= 1) { done = true; el.classList.add('is-done'); if (label) label.textContent = el.getAttribute('data-done') || 'Done'; if (onDone) onDone(); return; }
        raf = w.requestAnimationFrame(tick);
      }
      function start(e) { if (done) return; if (e.type === 'keydown' && (e.repeat || (e.key !== ' ' && e.key !== 'Enter'))) return; t0 = w.performance.now(); if (label) label.textContent = el.getAttribute('data-holding') || 'Keep holding'; raf = w.requestAnimationFrame(tick); }
      function stop() { if (done) return; w.cancelAnimationFrame(raf); set(0); if (label) label.textContent = idle; }
      el.addEventListener('pointerdown', start); el.addEventListener('keydown', start);
      ['pointerup', 'pointerleave', 'pointercancel', 'keyup', 'blur'].forEach(function (n) { el.addEventListener(n, stop); });
      return { reset: function () { done = false; el.classList.remove('is-done'); set(0); if (label) label.textContent = idle; } };
    },

    /* Slide to confirm: drag the thumb to the end; it springs back if released early. */
    slide: function (root, onDone) {
      var thumb = root.querySelector('.hy-slide__thumb'), x0 = 0, x = 0, max = 0, done = false, active = false;
      function set(v) { x = Math.max(0, Math.min(max, v)); thumb.style.transform = 'translateX(' + x + 'px)'; root.style.setProperty('--hy-p', max ? x / max : 0); }
      function finish() { done = true; set(max); root.classList.add('is-done'); thumb.setAttribute('aria-valuenow', 100); if (onDone) onDone(); }
      thumb.addEventListener('pointerdown', function (e) { if (done) return; active = true; max = root.clientWidth - thumb.offsetWidth - 8; x0 = e.clientX - x; thumb.setPointerCapture(e.pointerId); });
      thumb.addEventListener('pointermove', function (e) { if (active) set(e.clientX - x0); });
      thumb.addEventListener('pointerup', function () {
        if (!active) return; active = false;
        if (x >= max * 0.92) { finish(); return; }
        var from = x;
        if (w.Motion && !H.reduced()) w.Motion.animate(from, 0, { type: 'spring', visualDuration: 0.3, bounce: 0.18, onUpdate: set }); else set(0);
      });
      thumb.addEventListener('keydown', function (e) { if (!done && (e.key === 'Enter' || e.key === 'ArrowRight')) { max = root.clientWidth - thumb.offsetWidth - 8; finish(); } });
    },

    /* Number stepper: plus and minus around an input, clamped to min and max. */
    stepper: function (root) {
      var input = root.querySelector('input'), b = root.querySelectorAll('button'), step = +input.step || 1;
      function sync() { var v = +input.value; b[0].disabled = input.min !== '' && v <= +input.min; b[1].disabled = input.max !== '' && v >= +input.max; }
      b[0].addEventListener('click', function () { input.value = Math.max(input.min === '' ? -Infinity : +input.min, +input.value - step); sync(); });
      b[1].addEventListener('click', function () { input.value = Math.min(input.max === '' ? Infinity : +input.max, +input.value + step); sync(); });
      input.addEventListener('change', sync); sync();
    },

    /* Code input: one character per box, auto-advance, backspace goes back, paste fills. */
    pin: function (root, onDone) {
      var boxes = [].slice.call(root.querySelectorAll('input'));
      function check() { var v = boxes.map(function (i) { return i.value; }).join(''); if (v.length === boxes.length && onDone) onDone(v); }
      boxes.forEach(function (el, i) {
        el.addEventListener('input', function () { el.value = el.value.slice(-1); if (el.value && boxes[i + 1]) boxes[i + 1].focus(); check(); });
        el.addEventListener('keydown', function (e) { if (e.key === 'Backspace' && !el.value && boxes[i - 1]) boxes[i - 1].focus(); });
        el.addEventListener('paste', function (e) { e.preventDefault(); var t = (e.clipboardData.getData('text') || '').replace(/\s/g, ''); boxes.forEach(function (bx, n) { bx.value = t[n] || ''; }); check(); });
      });
    },

    /* Tag input: Enter or comma adds a tag, Backspace on empty removes the last. */
    tags: function (root) {
      var input = root.querySelector('input');
      function add(text) {
        text = text.trim(); if (!text) return;
        var chip = d.createElement('span'); chip.className = 'hy-chip'; chip.textContent = text;
        var x = d.createElement('button'); x.type = 'button'; x.className = 'hy-chip__x'; x.setAttribute('aria-label', 'Remove ' + text); x.textContent = '\u00d7';
        x.addEventListener('click', function () { chip.remove(); input.focus(); });
        chip.appendChild(x); root.insertBefore(chip, input);
      }
      root.addEventListener('click', function (e) { if (e.target === root) input.focus(); });
      [].forEach.call(root.querySelectorAll('.hy-chip__x'), function (x) { x.addEventListener('click', function () { x.parentNode.remove(); }); });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add(input.value); input.value = ''; }
        if (e.key === 'Backspace' && !input.value) { var chips = root.querySelectorAll('.hy-chip'); if (chips.length) chips[chips.length - 1].remove(); }
      });
    },

    /* Disclosure: a trigger that opens and closes a panel with materialise and dissolve. */
    disclose: function (trigger, panel) {
      function set(open) {
        trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open) { panel.hidden = false; H.materialise(panel, { duration: H.dur.base }); }
        else { var a = H.dissolve(panel); if (a && a.finished) a.finished.then(function () { if (trigger.getAttribute('aria-expanded') === 'false') panel.hidden = true; }); else panel.hidden = true; }
      }
      trigger.addEventListener('click', function () { set(trigger.getAttribute('aria-expanded') !== 'true'); });
      d.addEventListener('keydown', function (e) { if (e.key === 'Escape' && trigger.getAttribute('aria-expanded') === 'true') { set(false); trigger.focus(); } });
      return { set: set };
    },

    /* Bottom sheet: drag the handle between detents (visible heights in px, ascending);
       it settles on the nearest with the settle spring. Arrow keys step detents. */
    bottomSheet: function (sheet, detents) {
      var handle = sheet.querySelector('.hy-bsheet__handle') || sheet, h = sheet.offsetHeight, cur = detents.length - 1, y = 0, y0 = 0, active = false;
      function off(i) { return Math.max(0, h - detents[i]); }
      function set(v) { y = Math.max(off(detents.length - 1), Math.min(h - 32, v)); sheet.style.transform = 'translateY(' + y + 'px)'; }
      function go(i) {
        cur = Math.max(0, Math.min(detents.length - 1, i)); sheet.setAttribute('data-detent', cur);
        if (w.Motion && !H.reduced()) w.Motion.animate(y, off(cur), { type: 'spring', visualDuration: 0.2, bounce: 0, onUpdate: set }); else set(off(cur));
      }
      handle.addEventListener('pointerdown', function (e) { active = true; y0 = e.clientY - y; handle.setPointerCapture(e.pointerId); });
      handle.addEventListener('pointermove', function (e) { if (active) set(e.clientY - y0); });
      handle.addEventListener('pointerup', function () {
        if (!active) return; active = false; var best = 0, dist = Infinity;
        detents.forEach(function (v, i) { var dd = Math.abs(off(i) - y); if (dd < dist) { dist = dd; best = i; } }); go(best);
      });
      handle.addEventListener('keydown', function (e) { if (e.key === 'ArrowUp') { e.preventDefault(); go(cur + 1); } if (e.key === 'ArrowDown') { e.preventDefault(); go(cur - 1); } });
      set(off(cur)); sheet.setAttribute('data-detent', cur);
      return { go: go };
    },

    /* Swipe row: drag left to reveal the actions behind it; opens past a third of their width. */
    swipe: function (root) {
      var row = root.querySelector('.hy-swipe__row'), acts = root.querySelector('.hy-swipe__actions'), x = 0, x0 = 0, active = false, max = 0;
      function width() { max = [].reduce.call(acts.children, function (a, b) { return a + b.offsetWidth; }, 0); }
      function set(v) { x = Math.max(-max, Math.min(0, v)); row.style.transform = 'translateX(' + x + 'px)'; }
      function go(to) { root.classList.toggle('is-open', to < 0); if (w.Motion && !H.reduced()) w.Motion.animate(x, to, { type: 'spring', visualDuration: 0.2, bounce: 0, onUpdate: set }); else set(to); }
      row.addEventListener('pointerdown', function (e) { width(); active = true; x0 = e.clientX - x; row.setPointerCapture(e.pointerId); });
      row.addEventListener('pointermove', function (e) { if (active) set(e.clientX - x0); });
      row.addEventListener('pointerup', function () { if (!active) return; active = false; go(x < -max / 3 ? -max : 0); });
      return { open: function () { width(); go(-max); }, close: function () { go(0); } };
    },

    /* Tilt: the element leans towards the pointer (max degrees), a glare follows, and it settles back on leave. */
    tilt: function (el, max) {
      max = max || 9; if (H.reduced()) return;
      var rx = 0, ry = 0;
      function set(a, b) { rx = a; ry = b; el.style.setProperty('--hy-rx', a.toFixed(2) + 'deg'); el.style.setProperty('--hy-ry', b.toFixed(2) + 'deg'); }
      el.addEventListener('pointermove', function (e) {
        var r = el.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
        set((0.5 - y) * 2 * max, (x - 0.5) * 2 * max);
        el.style.setProperty('--hy-gx', (x * 100).toFixed(1) + '%'); el.style.setProperty('--hy-gy', (y * 100).toFixed(1) + '%'); el.style.setProperty('--hy-glare', 1);
      });
      el.addEventListener('pointerleave', function () {
        el.style.setProperty('--hy-glare', 0); var a = rx, b = ry;
        if (w.Motion) w.Motion.animate(1, 0, { type: 'spring', visualDuration: 0.3, bounce: 0.18, onUpdate: function (v) { set(a * v, b * v); } }); else set(0, 0);
      });
    },

    /* Magnetic: within `radius` px the element is pulled a fraction of the way to the pointer; it springs back outside. */
    magnetic: function (el, radius, pull) {
      radius = radius || 90; pull = pull || 0.35; if (H.reduced()) return;
      var x = 0, y = 0, inside = false;
      function set(a, b) { x = a; y = b; el.style.transform = 'translate(' + a.toFixed(1) + 'px,' + b.toFixed(1) + 'px)'; }
      d.addEventListener('pointermove', function (e) {
        var r = el.getBoundingClientRect(), cx = r.left - x + r.width / 2, cy = r.top - y + r.height / 2, dx = e.clientX - cx, dy = e.clientY - cy;
        if (Math.hypot(dx, dy) < radius) { inside = true; set(dx * pull, dy * pull); }
        else if (inside) { inside = false; var a = x, b = y; if (w.Motion) w.Motion.animate(1, 0, { type: 'spring', visualDuration: 0.3, bounce: 0.18, onUpdate: function (v) { set(a * v, b * v); } }); else set(0, 0); }
      });
    },

    /* Ticker: builds one rolling column per digit of `value` (a string such as "1,840"); call again to roll to a new value. */
    ticker: function (el, value) {
      var str = String(value), cols = el.querySelectorAll('.hy-ticker__col, .hy-ticker__sep');
      if (cols.length !== str.length) {
        el.innerHTML = str.split('').map(function (c) { return /\d/.test(c) ? '<span class="hy-ticker__col" aria-hidden="true">' + '0123456789'.split('').map(function (n) { return '<span>' + n + '</span>'; }).join('') + '</span>' : '<span class="hy-ticker__sep" aria-hidden="true">' + c + '</span>'; }).join('');
        cols = el.querySelectorAll('.hy-ticker__col, .hy-ticker__sep'); el.offsetWidth;
      }
      str.split('').forEach(function (c, i) { if (/\d/.test(c)) cols[i].style.setProperty('--hy-d', c); else cols[i].textContent = c; });
      el.setAttribute('aria-label', str);
    },

    /* Scramble: resolves `text` left to right out of random glyphs over `ms`. */
    scramble: function (el, text, ms) {
      ms = ms || 700; if (H.reduced()) { el.textContent = text; return; }
      var glyphs = 'ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%/+', start = performance.now();
      function frame(now) {
        var p = Math.min(1, (now - start) / ms), fixed = Math.floor(p * text.length), out = text.slice(0, fixed);
        for (var i = fixed; i < text.length; i++) out += text[i] === ' ' ? ' ' : glyphs[(Math.random() * glyphs.length) | 0];
        el.textContent = out; if (p < 1) requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
    },

    /* Split-flap: sets a row of cells to `text`, each cell turning through the alphabet until it lands. */
    flap: function (root, text) {
      var chars = ' ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:.-', n = +root.getAttribute('data-cells') || text.length; text = text.toUpperCase().padEnd(n, ' ').slice(0, n);
      if (root.children.length !== n) root.innerHTML = new Array(n + 1).join('<span class="hy-flap__cell"><span> </span></span>');
      root.setAttribute('aria-label', text.trim());
      [].forEach.call(root.children, function (cell, i) {
        var span = cell.firstChild, cur = Math.max(0, chars.indexOf(span.textContent)), target = Math.max(0, chars.indexOf(text[i]));
        if (H.reduced()) { span.textContent = text[i]; return; }
        (function step() {
          if (cur === target) return; cur = (cur + 1) % chars.length; span.textContent = chars[cur];
          cell.classList.remove('is-turning'); cell.offsetWidth; cell.classList.add('is-turning'); setTimeout(step, 45 + i * 4);
        })();
      });
    },

    /* Runs cb once Motion and anime.js exist. Pages normally load them with script
       tags; if a host page did not, fetch the same pinned builds. */
    ready: function (cb) {
      var need = [];
      if (!w.anime) need.push('https://cdn.jsdelivr.net/npm/animejs@4.5.0/dist/bundles/anime.umd.min.js');
      if (!w.Motion) need.push('https://cdn.jsdelivr.net/npm/motion@14.9.1/dist/motion.js');
      if (!need.length) { cb(); return; }
      var left = need.length;
      need.forEach(function (src) {
        var s = d.createElement('script'); s.src = src;
        s.onload = s.onerror = function () { if (--left === 0) cb(); };
        d.head.appendChild(s);
      });
    }
  };

  w.Hyaline = H;
  if (d.documentElement) H.tier();
})(window, document);
