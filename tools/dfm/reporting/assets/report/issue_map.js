/* Revision 10 §3.4 & §5.1 issue-map renderer, runtime badge geometry & post-scroll flash.
   Strictly zero added fields on reportDocument: marker badges, ranges, capsules and font sizes
   are derived deterministically at render time from standard marker grouping fields. */
(function (global) {
  'use strict';
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const mounted = new Set();
  const imgCache = new Map();
  const markerSelector = '[data-map-issues]';
  const rowSelector = '.issue-map-row[data-issue]';

  const node = (tag, cls, value) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (value !== undefined && value !== null) el.textContent = String(value);
    return el;
  };
  const add = (parent, ...children) => { parent.append(...children); return parent; };
  const text = value => document.createTextNode(String(value ?? ''));
  const parseNums = value => [...new Set(String(value || '').trim().split(/\s+/)
    .map(Number).filter(n => Number.isInteger(n) && n > 0))];

  function formatIssueTokens(values) {
    const ns = [...new Set(values.map(Number).filter(n => Number.isInteger(n) && n > 0))].sort((a, b) => a - b);
    const tokens = [];
    for (let i = 0; i < ns.length;) {
      let j = i;
      while (j + 1 < ns.length && ns[j + 1] === ns[j] + 1) j++;
      if (j - i >= 2) {
        tokens.push({ text: `${ns[i]}–${ns[j]}`, numbers: ns.slice(i, j + 1) });
      } else {
        for (let k = i; k <= j; k++) tokens.push({ text: String(ns[k]), numbers: [ns[k]] });
      }
      i = j + 1;
    }
    return tokens;
  }

  function runLabel(values) {
    return formatIssueTokens(values).map(t => t.text).join('、');
  }

  function measureTokenPx(str) {
    let w = 0;
    for (const ch of String(str)) w += (ch >= '0' && ch <= '9') ? 16.2 : 14.0;
    return w;
  }

  // Exact match to Python issue_map.build_badge_spec so rendered SVG geometry matches layout checks.
  function buildBadgeSpec(members) {
    const tokens = formatIssueTokens(members);
    const fontSize = 28.0;
    if (members.length === 1 && tokens[0].text.length <= 3) {
      const t = tokens[0];
      return {
        shape: 'circle',
        radius: 28.0,
        width: 56.0,
        height: 56.0,
        rx: 28.0,
        fontSize,
        text: t.text,
        rows: [[{ text: t.text, numbers: t.numbers, dx: 0.0, dy: 10.1 }]]
      };
    }

    const gap = 16.0;
    const padX = 22.0;
    const rowsTokens = [];
    let cur = [];
    let curW = 0.0;
    for (const tok of tokens) {
      const tw = measureTokenPx(tok.text);
      const addW = cur.length ? gap + tw : tw;
      if (cur.length && (cur.length >= 4 || curW + addW > 265.0)) {
        rowsTokens.push(cur);
        cur = [tok];
        curW = tw;
      } else {
        cur.push(tok);
        curW += addW;
      }
    }
    if (cur.length) rowsTokens.push(cur);

    const rowWidths = rowsTokens.map(
      row => row.reduce((s, t) => s + measureTokenPx(t.text), 0) + gap * (row.length - 1)
    );
    const width = Math.max(56.0, Math.round((Math.max(...rowWidths) + 2.0 * padX) * 10) / 10);
    const numRows = rowsTokens.length;
    const rowPitch = 38.0;
    const height = Math.round((56.0 + (numRows - 1) * rowPitch) * 10) / 10;
    const rx = numRows === 1 ? 28.0 : 16.0;

    const firstBaselineDy = -((numRows - 1) * rowPitch) / 2.0 + 10.1;
    const laidRows = rowsTokens.map((row, rIdx) => {
      const dy = Math.round((firstBaselineDy + rIdx * rowPitch) * 100) / 100;
      let cursor = -rowWidths[rIdx] / 2.0;
      return row.map(tok => {
        const tw = measureTokenPx(tok.text);
        const dx = Math.round((cursor + tw / 2.0) * 100) / 100;
        cursor += tw + gap;
        return { text: tok.text, numbers: tok.numbers, dx, dy };
      });
    });

    return {
      shape: 'rect',
      radius: null,
      width,
      height,
      rx,
      fontSize,
      text: tokens.map(t => t.text).join(' '),
      rows: laidRows
    };
  }

  /* Spec Rev-10 §5.1: scroll target into viewport FIRST, then start the 1s flash animation
     only after the target element has entered the viewport and scroll has settled. */
  function isElementInViewport(el) {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    const vh = window.innerHeight || document.documentElement.clientHeight || 900;
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    return r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw;
  }

  function flashAfterScroll(scrollTarget, flashEl, cls, durationMs = 1050, block = 'center') {
    if (!scrollTarget || !flashEl) return;
    if (typeof flashEl._dfmFlashCleanup === 'function') {
      flashEl._dfmFlashCleanup();
    }
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const startY = window.scrollY;
    flashEl.classList.remove(cls);
    scrollTarget.scrollIntoView({ block, behavior: reduced ? 'instant' : 'smooth' });

    let done = false;
    let settleTimer = 0;
    let maxTimer = 0;
    let clearClsTimer = 0;
    let io = null;
    let raf1 = 0;
    let raf2 = 0;

    const cleanupListeners = () => {
      clearTimeout(settleTimer);
      clearTimeout(maxTimer);
      cancelAnimationFrame(raf1);
      cancelAnimationFrame(raf2);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('scrollend', onScrollEnd);
      if (io) { io.disconnect(); io = null; }
    };

    const fullCleanup = () => {
      done = true;
      cleanupListeners();
      clearTimeout(clearClsTimer);
      flashEl.classList.remove(cls);
      delete flashEl._dfmFlashCleanup;
    };
    flashEl._dfmFlashCleanup = fullCleanup;

    const triggerFlash = () => {
      if (done) return;
      done = true;
      cleanupListeners();
      if (!flashEl.isConnected) return;
      if (reduced && cls !== 'issue-map-flash') return;
      flashEl.classList.remove(cls);
      void flashEl.offsetWidth;
      flashEl.classList.add(cls);
      clearClsTimer = setTimeout(() => {
        flashEl.classList.remove(cls);
        if (flashEl._dfmFlashCleanup === fullCleanup) delete flashEl._dfmFlashCleanup;
      }, durationMs);
    };

    if (reduced) {
      triggerFlash();
      return;
    }

    const scheduleSettle = (delayMs) => {
      clearTimeout(settleTimer);
      settleTimer = setTimeout(() => {
        if (isElementInViewport(flashEl)) triggerFlash();
      }, delayMs);
    };

    const onScroll = () => {
      scheduleSettle(120);
    };

    const onScrollEnd = () => {
      if (isElementInViewport(flashEl)) triggerFlash();
      else scheduleSettle(80);
    };

    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('scrollend', onScrollEnd, { passive: true });
    if (typeof IntersectionObserver === 'function') {
      io = new IntersectionObserver(entries => {
        if (entries.some(e => e.isIntersecting)) {
          scheduleSettle(120);
        }
      }, { threshold: 0.1 });
      io.observe(flashEl);
    }

    // If element was already in viewport and no smooth scroll moved the page, flash promptly.
    raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => {
        if (!done && Math.abs(window.scrollY - startY) < 1 && isElementInViewport(flashEl)) {
          triggerFlash();
        }
      });
    });

    // Safety ceiling so flash always fires even if a custom scroll container omits scrollend.
    maxTimer = setTimeout(() => {
      if (!done && isElementInViewport(flashEl)) triggerFlash();
    }, 1500);
  }

  function loadImg(src) {
    if (!src) return Promise.resolve(null);
    let p = imgCache.get(src);
    if (!p) {
      p = new Promise(resolve => {
        const im = new Image();
        im.onload = () => resolve(im);
        im.onerror = () => resolve(null);
        im.src = src;
      });
      imgCache.set(src, p);
    }
    return p;
  }

  function resolveAsset(D, uri, assetIdx) {
    if (uri) return uri;
    if (Number.isInteger(assetIdx) && D.image_assets && D.image_assets[assetIdx]) {
      return D.image_assets[assetIdx];
    }
    return '';
  }

  function buildMarkerSvg(ev) {
    const vp = ev.viewport || [1600, 1067];
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.classList.add('marker-layer');
    svg.setAttribute('viewBox', `0 0 ${vp[0]} ${vp[1]}`);
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    const el = (tag, attrs, textVal, parent = svg) => {
      const n = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
      if (textVal !== undefined) n.textContent = String(textVal);
      parent.append(n);
      return n;
    };

    // Group standard per-issue markers by existing `group_id` field (zero added reportDocument fields).
    const groupsMap = new Map();
    for (const m of (ev.markers || [])) {
      const key = (m.group_id !== undefined && m.group_id !== null) ? `g:${m.group_id}` : `s:${m.number}`;
      let list = groupsMap.get(key);
      if (!list) { list = []; groupsMap.set(key, list); }
      list.push(m);
    }
    const groups = [...groupsMap.values()].sort(
      (a, b) => Math.min(...a.map(x => Number(x.number))) - Math.min(...b.map(x => Number(x.number)))
    );

    for (const grp of groups) {
      const nums = grp.map(m => Number(m.number)).filter(n => Number.isInteger(n) && n > 0).sort((a, b) => a - b);
      if (!nums.length) continue;
      const spec = buildBadgeSpec(nums);
      const leaderItem = grp.find(m => m.leader) || grp[0];
      const anc = leaderItem.group_center || leaderItem.anchor || [0, 0];
      const lbl = leaderItem.label || anc;
      const end = leaderItem.leader_end || lbl;
      const g = el('g', {
        class: 'mkg',
        'data-map-issues': nums.join(' '),
        role: 'button',
        tabindex: '0',
        'aria-label': `问题 ${runLabel(nums)}`
      });
      el('path', { class: 'ldr', d: `M${anc[0]} ${anc[1]} L${end[0]} ${end[1]}` }, undefined, g);
      el('circle', { class: 'anc', cx: anc[0], cy: anc[1], r: 5 }, undefined, g);
      if (spec.shape === 'circle') {
        el('circle', { class: 'mk', cx: lbl[0], cy: lbl[1], r: spec.radius }, undefined, g);
      } else {
        const bx = Math.round((lbl[0] - spec.width / 2) * 100) / 100;
        const by = Math.round((lbl[1] - spec.height / 2) * 100) / 100;
        el('rect', { class: 'mk', x: bx, y: by, width: spec.width, height: spec.height, rx: spec.rx }, undefined, g);
      }
      const txt = el('text', { class: 'mkt', 'font-size': spec.fontSize }, undefined, g);
      for (const row of spec.rows) {
        for (const item of row) {
          el('tspan', {
            x: Math.round((lbl[0] + item.dx) * 100) / 100,
            y: Math.round((lbl[1] + item.dy) * 100) / 100,
            'data-map-part': item.numbers.join(' ')
          }, item.text, txt);
        }
      }
    }
    return svg;
  }

  function splitBasisColumn(issuesList) {
    const raw = issuesList.map(i => {
      const c = i.condition_groups?.[0]?.conditions?.[0];
      return String(c?.basis_text || '').trim();
    });
    const nonEmpty = raw.filter(Boolean);
    if (new Set(nonEmpty).size <= 1) {
      return { showReference: false, referenceLabel: '', values: raw.map(() => '') };
    }
    const splitParts = nonEmpty.map(s => {
      const idx = s.indexOf(' ');
      return idx > 0 ? [s.slice(0, idx), s.slice(idx + 1)] : ['', s];
    });
    const prefixes = new Set(splitParts.map(x => x[0]).filter(Boolean));
    if (prefixes.size === 1 && splitParts.every(x => x[0])) {
      const label = [...prefixes][0];
      return {
        showReference: true,
        referenceLabel: label,
        values: raw.map(s => (s.startsWith(label + ' ') ? s.slice(label.length + 1) : (s || '—')))
      };
    }
    return {
      showReference: true,
      referenceLabel: '',
      values: raw.map(s => s || '—')
    };
  }

  function drawHover(wrap, ev, D, numbersOrNull) {
    wrap.querySelectorAll('canvas.rv-hover-image').forEach(c => c.remove());
    if (!numbersOrNull || !numbersOrNull.length) return;
    const hl = ev?.hover_layers;
    if (!hl || !hl.items) return;
    const matched = numbersOrNull.map(n => hl.items[String(n)]).filter(Boolean);
    if (!matched.length) return;
    const [vw, vh] = hl.viewport || ev.viewport || [1600, 1067];
    const canvas = document.createElement('canvas');
    canvas.className = 'image rv-hover-image rv-screen';
    canvas.width = vw;
    canvas.height = vh;
    const token = String(Date.now()) + ':' + numbersOrNull.join(',');
    canvas.dataset.hoverToken = token;
    wrap.insertBefore(canvas, wrap.querySelector('.marker-layer') || null);

    const baseSrc = resolveAsset(D, hl.base_uri, hl.base_asset);
    const edgeSrc = resolveAsset(D, hl.edge_uri, hl.edge_asset);
    const masks = matched.map(it => ({
      src: resolveAsset(D, it.data_uri, it.asset),
      bbox: it.bbox || [0, 0, vw, vh]
    })).filter(it => it.src);

    Promise.all([
      loadImg(baseSrc),
      loadImg(edgeSrc),
      ...masks.map(m => loadImg(m.src).then(img => ({ img, bbox: m.bbox })))
    ]).then(([baseImg, edgeImg, ...loadedMasks]) => {
      if (!canvas.isConnected || canvas.dataset.hoverToken !== token) return;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.clearRect(0, 0, vw, vh);
      if (baseImg) ctx.drawImage(baseImg, 0, 0, vw, vh);
      for (const m of loadedMasks) {
        if (!m.img) continue;
        const [bx, by, bw, bh] = m.bbox;
        ctx.drawImage(m.img, bx, by, bw, bh);
      }
      if (edgeImg) ctx.drawImage(edgeImg, 0, 0, vw, vh);
    });
  }

  function buildTable(rows, showReference) {
    const tbl = node('table', 'tbl issue-map-table'), head = node('tr');
    for (const [label, cls] of [['问题', ''], ['部位', ''], ['实测', 'r'],
      ...(showReference ? [['基准', 'r']] : [])]) {
      const th = node('th', cls, label); th.scope = 'col'; head.append(th);
    }
    const tbody = node('tbody');
    for (const issue of rows) {
      const tr = node('tr', 'issue-map-row');
      tr.dataset.issue = String(issue.number); tr.tabIndex = 0;
      tr.setAttribute('aria-label', `问题 ${issue.number}，${issue.location}，实测 ${issue.measured}，打开三维查看`);
      add(tr, node('td', 'qn num', issue.number), node('td', 'issue-map-location', issue.location),
        node('td', 'n', issue.measured));
      if (showReference) tr.append(node('td', 'n', issue.reference ?? '—'));
      tbody.append(tr);
    }
    return add(tbl, add(node('thead'), head), tbody);
  }

  function render(data, callbacks = {}) {
    const issues = data.issues || [];
    if (!issues.length || issues.length > 30) throw new Error('An issue-map page requires 1–30 issues.');
    if (new Set(issues.map(i => i.number)).size !== issues.length ||
        issues.some((i, index) => !Number.isInteger(i.number) || i.number < 1 ||
          (index > 0 && issues[index - 1].number >= i.number))) {
      throw new Error('Issue-map rows must have unique ascending public problem numbers.');
    }
    const stage = node('section', 'stage issue-map-stage');
    stage.dataset.pageKind = 'issue-map';
    const rp = node('div', 'rp issue-map-page'); stage.append(rp);
    const eyebrow = add(node('div', 'eb'), text('风险类别 '), node('span', 'num', data.categoryNumber), text(' · 问题定位'));
    const rh = add(node('div', 'rh'), add(node('div'), eyebrow,
      node('div', 'ttl', `${data.categoryLabel} · 问题定位`)));
    const checkName = add(node('span', 'issue-map-check-name'), node('b', '', data.checkName));
    if (data.applicability) checkName.append(node('span', 'i2 f12', ` · ${data.applicability}`));
    const count = add(node('span', 'issue-map-count'), text('判定 '), node('b', 'num', data.evaluationCount),
      text('\u00a0处　未通过 '), node('b', 'num', data.failCount), text('　本页 '),
      node('b', 'num', issues.length > 1 ? `${issues[0].number}–${issues[issues.length - 1].number}` : String(issues[0].number)));
    const checkHeader = add(node('div', 'issue-map-check-header'), checkName, count,
      node('span', 'pill issue-map-requirement', `要求 ${data.requirement}`));
    const visual = node('div', 'vis issue-map-visual');
    if (data.imageElement instanceof Element) visual.append(data.imageElement);
    else throw new Error('Pass a trusted fixed-evidence imageElement; raw report text is never HTML.');
    if (data.penetrating) visual.append(node('span', 'issue-map-penetrating', '穿透显示'));
    const legend = node('div', 'lg issue-map-legend');
    if (data.hasExact) legend.append(add(node('span'), node('span', 'sw x'), text('准确位置')));
    if (data.hasRange !== false) legend.append(add(node('span'), node('span', 'sw p'), text('所在范围')));
    if (data.caption) legend.append(node('span', 'i3', data.caption));
    const left = add(node('div', 'issue-map-visual-column'), visual, legend);
    const showReference = data.showReference === true;
    const tables = add(node('div', 'issue-map-tables'), buildTable(issues.slice(0, 15), showReference));
    if (issues.length > 15) tables.append(buildTable(issues.slice(15), showReference));
    const note = node('div', 'issue-map-table-note f11 i3');
    if (showReference && data.referenceLabel) note.append(text(`基准：${data.referenceLabel}　`));
    note.append(text('规则说明与判定分布 '));
    if (data.rulePage !== undefined && data.rulePage !== null) {
      const link = node('button', 'issue-map-rule-link', `第 ${data.rulePage} 页`); link.type = 'button';
      link.dataset.rulePage = String(data.rulePage); note.append(link);
    } else note.append(text(data.ruleReferenceText || '见类别页'));
    const body = add(node('div', 'issue-map-body report-body'), left,
      add(node('div', 'issue-map-table-column'), tables, note));
    const identity = add(node('span'), text(`${data.reportName}　`), node('span', 'num', data.reportNumber));
    if (data.localRevision) identity.append(text(`　本地修订 ${data.localRevision}`));
    const footer = add(node('div', 'rf'), identity, node('span', 'pgn',
      data.page && data.total ? `${data.page} / ${data.total}` : ''));
    add(rp, rh, checkHeader, body, footer);
    stage.issueMapController = bind(stage, callbacks);
    return stage;
  }

  function bind(stage, callbacks = {}) {
    const rp = stage.querySelector('.issue-map-page');
    if (!rp) throw new Error('Missing issue-map page.');
    if (stage.issueMapController) stage.issueMapController.destroy();
    const rowEls = () => [...stage.querySelectorAll(rowSelector)];
    const markers = () => [...stage.querySelectorAll(markerSelector)];
    let current = '';

    function clear() {
      current = ''; rp.classList.remove('issue-map-dim');
      stage.querySelectorAll('.issue-map-on,.issue-map-part,.issue-map-hit').forEach(el =>
        el.classList.remove('issue-map-on', 'issue-map-part', 'issue-map-hit'));
      callbacks.highlight?.(null, stage);
    }

    function hot(ns, fromRow = false) {
      const sorted = [...new Set(ns)].sort((a, b) => a - b);
      const identity = `${fromRow ? 'r' : 'm'}:${sorted.join(' ')}`;
      if (identity === current) return;
      clear(); current = identity; const set = new Set(sorted);
      rp.classList.add('issue-map-dim');
      for (const marker of markers()) {
        const own = parseNums(marker.dataset.mapIssues), hit = own.some(n => set.has(n));
        marker.classList.toggle('issue-map-on', hit);
        marker.classList.toggle('issue-map-part', hit && fromRow && own.length > 1);
        for (const part of marker.querySelectorAll('[data-map-part]'))
          part.classList.toggle('issue-map-hit', parseNums(part.dataset.mapPart).some(n => set.has(n)));
      }
      for (const row of rowEls()) row.classList.toggle('issue-map-on', set.has(Number(row.dataset.issue)));
      callbacks.highlight?.(sorted, stage);
    }

    function target(event) {
      const source = event.target instanceof Element ? event.target : event.target?.parentElement;
      const el = source?.closest(`${rowSelector},${markerSelector}`);
      return el && stage.contains(el) ? el : null;
    }
    function targetNumbers(el) {
      return el.matches(rowSelector) ? [Number(el.dataset.issue)] : parseNums(el.dataset.mapIssues);
    }
    function over(event) { const el = target(event); if (el) hot(targetNumbers(el), el.matches(rowSelector)); }
    function out(event) {
      const next = event.relatedTarget instanceof Element ? event.relatedTarget.closest(`${rowSelector},${markerSelector}`) : null;
      if (!next || !stage.contains(next)) clear();
    }
    function click(event) {
      const source = event.target instanceof Element ? event.target : null;
      const rule = source?.closest('.issue-map-rule-link');
      if (rule) { callbacks.gotoRule?.(Number(rule.dataset.rulePage), rule); return; }
      const el = target(event), ns = el ? targetNumbers(el) : [];
      if (ns.length) callbacks.openIssue?.(ns[0], el, ns);
    }
    function key(event) {
      if (event.key === 'Enter' || event.key === ' ') {
        if (!target(event)) return; event.preventDefault(); click(event);
      } else if (event.key === 'Escape') clear();
    }

    stage.addEventListener('pointerover', over); stage.addEventListener('pointerout', out);
    stage.addEventListener('focusin', over); stage.addEventListener('focusout', out);
    stage.addEventListener('click', click); stage.addEventListener('keydown', key);

    const api = {
      stage,
      clear, hot,
      revealIssue(number, options = {}) {
        const row = rowEls().find(el => Number(el.dataset.issue) === Number(number));
        if (!row) return false;
        clear();
        stage.querySelectorAll('.issue-map-flash').forEach(el => {
          if (typeof el._dfmFlashCleanup === 'function') el._dfmFlashCleanup();
          else el.classList.remove('issue-map-flash');
        });
        if (options.scroll === false) {
          row.classList.remove('issue-map-flash'); void row.offsetWidth; row.classList.add('issue-map-flash');
          setTimeout(() => row.classList.remove('issue-map-flash'), 1050);
        } else {
          flashAfterScroll(stage, row, 'issue-map-flash', 1050, 'start');
        }
        callbacks.onReveal?.(Number(number), stage);
        return true;
      },
      destroy() {
        clear(); mounted.delete(api);
        stage.removeEventListener('pointerover', over); stage.removeEventListener('pointerout', out);
        stage.removeEventListener('focusin', over); stage.removeEventListener('focusout', out);
        stage.removeEventListener('click', click); stage.removeEventListener('keydown', key);
      }
    };
    mounted.add(api);
    return api;
  }

  function pruneMounted() {
    for (const api of [...mounted]) {
      if (!api.stage?.isConnected) api.destroy();
    }
  }

  function resetAll() {
    pruneMounted();
    for (const api of mounted) api.clear();
  }

  global.__renderIssueMapPage = function (p, plan, D, cats, issues, evidence) {
    const cat = cats[p.category];
    const check = cat.checks[p.check_index] || cat.checks[0];
    const byNum = new Map(issues.map(i => [i.number, i]));
    const pageIssues = (p.issue_numbers || []).map(n => byNum.get(n)).filter(Boolean);
    const ev = evidence[p.evidence_index];
    const basis = splitBasisColumn(pageIssues);

    const wrap = document.createElement('div');
    wrap.className = 'issue-map-image';
    const im = document.createElement('img');
    im.className = 'image';
    im.alt = ev.caption || '问题定位整件图';
    im.dataset.evidence = String(p.evidence_index);
    im.src = resolveAsset(D, ev.data_uri, ev.image_asset);
    wrap.append(im, buildMarkerSvg(ev));

    let rulePage = null;
    if (plan && Array.isArray(plan.pages)) {
      const idx = plan.pages.findIndex(
        pg => pg.kind === 'category' && pg.category === p.category &&
          Array.isArray(pg.blocks) && pg.blocks.some(b => b.index === p.check_index)
      );
      if (idx >= 0) rulePage = idx + 1;
    }

    const hasExact = pageIssues.some(i => i.location?.kind === 'exact');
    const hasRange = pageIssues.some(i => i.location?.kind !== 'exact');
    const counts = check.counts || {};
    const evalTotal = counts.total ?? ((counts.pass || 0) + (counts.fail || 0) + (counts.indeterminate || 0) + (counts.not_applicable || 0));

    return render({
      categoryNumber: String(cat.number).padStart(2, '0'),
      categoryLabel: cat.name,
      checkName: check.display_name,
      applicability: check.context || '',
      evaluationCount: evalTotal,
      failCount: counts.fail ?? (check.issue_numbers || []).length,
      requirement: check.requirement || pageIssues[0]?.requirement_text || '',
      issues: pageIssues.map((iss, idx) => {
        const cond = iss.condition_groups?.[0]?.conditions?.[0];
        return {
          number: iss.number,
          location: iss.part_name,
          measured: cond?.measured_text ?? (iss.measured || []).map(m => m.text).join('；'),
          reference: basis.values[idx]
        };
      }),
      showReference: basis.showReference,
      referenceLabel: basis.referenceLabel,
      imageElement: wrap,
      hasExact,
      hasRange,
      penetrating: ev.display_note === '穿透显示',
      caption: hasRange ? '黄色是问题所在范围，不是准确的问题区域。' : (ev.caption || ''),
      reportName: D.report.display_name,
      reportNumber: D.report.public_id,
      localRevision: D.report.local_revision || 0,
      rulePage,
      ruleReferenceText: rulePage ? `第 ${rulePage} 页` : '见类别页'
    }, {
      highlight(numbersOrNull) {
        drawHover(wrap, ev, D, numbersOrNull);
      },
      openIssue(number, opener) {
        global.reportRuntime?.viewer?.open({ issueNumber: number, opener });
      },
      gotoRule(pageNo) {
        global.reportRuntime?.scrollToPage?.(pageNo);
      }
    });
  };

  global.addEventListener('beforeprint', resetAll);
  global.DFMIssueMap = Object.freeze({
    render,
    bind,
    runLabel,
    formatIssueTokens,
    buildBadgeSpec,
    buildMarkerSvg,
    flashAfterScroll,
    resetAll,
    revealIssue(number, options) {
      pruneMounted();
      for (const api of mounted) {
        if (api.revealIssue(number, options)) return true;
      }
      return false;
    }
  });
})(window);
