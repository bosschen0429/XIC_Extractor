(() => {
  const FOCUS_QUESTION = {minority_counted: '是否抓錯峰', minority_not_counted: '是否漏抓', minority_and_doubted: '需先看'};
  const NO_CURVES = {
    absent: file => `找不到這份結果的曲線檔 ${file}。把分析輸出的同名曲線檔放在結果檔旁邊，或重新分析，即可看 XIC。`,
    unbound: file => `${file} 不是這次分析的曲線，未顯示。重新分析即可看 XIC。`,
    saved: () => '這筆結果沒有保存曲線。',
  };
  const EVIDENCE_STATUS = {matched: '符合', not_matched: '不符合', not_acquired: '沒有 MS2', not_evaluated: '未評估', TRUE: '是', FALSE: '否', pass: '通過', fail: '未通過'};
  const THUMB = {width: 136, height: 42};
  const LOADING_NOTICE_MS = 150;
  const ISTD_SHARE = 0.42;

  function mountReview(container, batch, host) {
    const esc = text => String(text).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
    const number = value => typeof value === 'number' && Number.isFinite(value) ? value : null;
    const provided = value => value !== null && value !== undefined && value !== '';
    const area = value => value === null ? 'ND' : scientific(value);
    const exact = (value, digits) => value === null ? 'ND' : value.toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits});
    const decision = value => value === true || value === 'TRUE' ? true : value === false || value === 'FALSE' ? false : null;

    const targets = batch.targets.map(t => ({
      label: t.label, isIstd: t.role === 'ISTD', counted: t.counted, total: t.total, unknown: t.count_unknown,
      focusKind: t.focus_kind, focus: t.focus_samples,
    }));
    const targetOf = new Map(targets.map(t => [t.label, t]));
    const sampleOf = new Map(batch.samples.map(s => [s.id, s]));
    const rowNames = window.XicUI.distinctLabels(batch.samples.map(s => s.label || s.id));
    const leftOut = new Set(batch.left_out_groups);
    const pairOf = t => batch.istd_pairs[t.label] || null;
    const placed = new Set();
    function withIstds(list) {
      const families = Map.groupBy(list.filter(t => !t.isIstd), t => pairOf(t) || t.label);
      const ordered = [...families].flatMap(([key, members]) => {
        const istd = targetOf.get(key);
        return istd?.isIstd && !placed.has(istd) ? [...members, istd] : members;
      });
      for (const t of [...ordered, ...list]) placed.add(t);
      return [...ordered, ...list.filter(t => !ordered.includes(t))];
    }
    const railSections = [
      ['需先看', withIstds(targets.filter(t => t.focus.length))],
      ['其他目標', withIstds(targets.filter(t => !t.focus.length && !placed.has(t)))],
    ].filter(([, list]) => list.length);
    const railOrder = railSections.flatMap(([, list]) => list.map(t => t.label));
    const attention = railOrder.flatMap(target => targetOf.get(target).focus.map(sample => ({target, sample})));

    const state = {target: null, sample: null, wanted: null, entering: false, onlyLook: false, view: 'near', zoom: null, moreOpen: false};
    const loaded = new Map();
    let plot = null, reading = null, drag = null, waiting = 0, destroyed = false;

    const root = document.createElement('div');
    root.className = 'xic-inspector tgr';
    root.innerHTML = '<nav class="tgr-rail" aria-label="目標"></nav><section class="tgr-samples" aria-label="樣本"></section>'
      + '<section class="tgr-detail" aria-label="所選樣本的 XIC"><div class="tgr-d-body"></div>'
      + '<details class="tgr-more" hidden><summary>明細</summary><div class="tgr-more-body"></div></details></section>';
    const [rail, samples, detail] = root.children;
    const search = document.createElement('input');
    search.type = 'search';
    search.placeholder = '搜尋樣本或組別';
    search.setAttribute('aria-label', search.placeholder);
    const [body, more] = detail.children;
    container.replaceChildren(root);

    function row(record, look, curve) {
      const start = number(record.PeakStart), end = number(record.PeakEnd), bounded = start !== null && end !== null && start < end;
      return {
        counted: decision(record['Counted Detection']), rt: number(record.RT), area: number(record.Area),
        start: bounded ? start : null, end: bounded ? end : null,
        basis: record['依據'] || '', doubts: record['疑點'] || '', look, curve: curve || null,
      };
    }
    function buildModel(target, item) {
      const d = item.details, cfg = d.target, curves = item.saved_curves, paired = d.istd_records || {};
      const pair = provided(cfg['ISTD Pair']) && Object.keys(paired).length ? cfg['ISTD Pair'] : null;
      const low = number(cfg['RT min']), high = number(cfg['RT max']);
      const expected = low !== null && high !== null ? (low + high) / 2 : null;
      const grouped = new Map();
      for (const record of d.records) {
        const name = record.SampleName, info = sampleOf.get(name), saved = curves.samples[name] || {};
        const istd = pair && paired[name] ? row(paired[name], paired[name].attention_labels, saved.istd) : null;
        const sample = {
          ...row(record, d.attention_labels[name] || [], saved.target),
          name, title: info?.label || name, group: info?.group || '', istd,
        };
        sample.ref = pair ? istd?.rt ?? sample.rt ?? expected : null;
        grouped.set(sample.group, [...(grouped.get(sample.group) || []), sample]);
      }
      const groups = [...grouped].sort(([a], [b]) => Number(leftOut.has(a)) - Number(leftOut.has(b)));
      const all = groups.flatMap(([, list]) => list);
      if (!pair) {
        const apexes = all.map(s => s.rt ?? expected).filter(rt => rt !== null);
        const shared = apexes.length ? (Math.min(...apexes) + Math.max(...apexes)) / 2 : null;
        for (const s of all) s.ref = shared;
      }
      return {
        ...target, cfg, pair, pairCfg: d.istd_target, shared: !pair, samples: all, groups,
        istdFocus: pair ? targetOf.get(pair)?.focus || [] : [], lacksCurves: curves.state !== 'saved', noCurves: NO_CURVES[curves.state](curves.file),
        methodEvidence: d.method_evidence || [], deltaEvidence: d.delta_mass_evidence || [], deltaIons: d.delta_mass_ions || [],
      };
    }

    const model = () => loaded.get(state.target)?.model || null;
    const lookFirst = m => [...m.focus, ...m.istdFocus.filter(name => !m.focus.includes(name))];
    const inScope = (m, s) => !state.onlyLook || m.focus.includes(s.name);
    function visible(m) {
      const query = search.value.trim().toLowerCase();
      return m.samples.filter(s => inScope(m, s) && (!query ||
        [s.name, s.title, s.group].some(value => value.toLowerCase().includes(query))));
    }
    const current = m => m.samples.find(s => s.name === state.sample) || null;
    const stateText = s => s.counted === true ? '計入' : s.counted === null ? '未記錄' : s.area !== null ? '未計入' : 'ND';
    const valueText = s => s.counted === true && s.area !== null ? area(s.area) : stateText(s);

    function halfWindow(m) {
      const pad = m.shared ? 0.4 : 0.2;
      let reach = m.shared ? 0.6 : 1;
      for (const s of m.samples) {
        if (s.start !== null && s.ref !== null) reach = Math.max(reach, s.ref - s.start + pad, s.end - s.ref + pad);
      }
      return Math.min(m.shared ? 2.4 : 1.5, reach);
    }
    function span(times, lo, hi) {
      let a = 0;
      while (a < times.length && times[a] < lo) a += 1;
      let b = a;
      while (b < times.length && times[b] <= hi) b += 1;
      return [a, b];
    }
    function peak(values, a, b) {
      let top = 0;
      for (let i = a; i < b; i += 1) if (values[i] > top) top = values[i];
      return top;
    }
    function path(times, values, a, b, x, y) {
      let d = '';
      for (let i = a; i < b; i += 1) d += `${i === a ? 'M' : 'L'}${x(times[i]).toFixed(1)} ${y(values[i]).toFixed(1)}`;
      return d;
    }
    const filled = (times, values, a, b, x, y, base) => a >= b ? ''
      : `${path(times, values, a, b, x, y)}L${x(times[b - 1]).toFixed(1)} ${base}L${x(times[a]).toFixed(1)} ${base}Z`;
    const drawn = curve => curve.smoothed || curve.raw;
    const forMost = values => values.sort((p, q) => p - q)[Math.ceil((values.length - 1) * 0.9)];
    const counted = r => r?.counted === true && r.start !== null;
    function thumbHalf(m) {
      const reach = m.samples.filter(s => counted(s) && s.ref !== null).map(s => Math.max(s.ref - s.start, s.end - s.ref));
      return reach.length ? Math.min(halfWindow(m), forMost(reach) + 0.15) : halfWindow(m);
    }
    function sharedTop(m, half, resultOf) {
      const drawable = m.samples.filter(s => s.ref !== null && resultOf(s)?.curve);
      const own = drawable.map(resultOf).filter(counted).map(r => peak(drawn(r.curve), ...span(r.curve.rt, r.start, r.end)));
      return Math.max(1, own.length ? forMost(own) * 1.1
        : Math.max(...drawable.map(s => peak(drawn(resultOf(s).curve), ...span(resultOf(s).curve.rt, s.ref - half, s.ref + half)))));
    }

    function thumb(m, s, half, tops) {
      const {width, height} = THUMB, lo = s.ref - half, hi = s.ref + half, base = height - 1;
      const x = rt => (rt - lo) / (hi - lo) * width;
      const scaled = top => value => base - Math.min(1, Math.max(0, value) / top) * (height - 5);
      let marks = `<line class="tgr-base" x1="0" x2="${width}" y1="${base}" y2="${base}"/>`;
      const istd = s.istd?.curve;
      if (istd) {
        const [a, b] = span(istd.rt, lo, hi), y = scaled(tops.istdTop);
        marks += `<path class="tgr-istd-fill" d="${filled(istd.rt, drawn(istd), a, b, x, y, base)}"/><path class="tgr-istd-line" d="${path(istd.rt, drawn(istd), a, b, x, y)}"/>`;
      }
      const y = scaled(tops.top), times = s.curve.rt, line = drawn(s.curve), [a, b] = span(times, lo, hi);
      if (s.start !== null) {
        const [from, to] = span(times, s.start, s.end);
        marks += `<path class="tgr-fill" d="${filled(times, line, from, to, x, y, base)}"/>`;
      }
      marks += `<path class="tgr-line tgr-beside" d="${path(times, line, a, b, x, y)}"/>`;
      if (s.start !== null) marks += `<path class="tgr-line" d="${path(times, line, ...span(times, s.start, s.end), x, y)}"/>`;
      return `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" class="${s.counted === true ? '' : 'tgr-off'} ${m.isIstd ? 'tgr-as-istd' : ''}" aria-hidden="true">${marks}</svg>`;
    }

    const nameHtml = name => esc(name).replace(/[_-]/g, '$&<wbr>');
    const doubted = s => [...s.look, ...(s.istd?.look.length ? [`ISTD ${s.istd.look.join('、')}`] : []), ...(s.counted === null ? ['未記錄判定'] : [])];
    function methodHtml(cfg) {
      const low = cfg['RT min'], high = cfg['RT max'];
      return [
        `<span>m/z <b>${esc(cfg['m/z'])}</b></span>`,
        provided(low) && provided(high) ? `<span>${low === high ? `預期 RT <b>${esc(low)}</b>` : `RT <b>${esc(low)}–${esc(high)}</b>`} min</span>` : '',
        provided(cfg['ppm tol']) ? `<span><b>${esc(cfg['ppm tol'])}</b> ppm</span>` : '',
        provided(cfg.Specificity) ? `<span class="tgr-spec">${esc(cfg.Specificity)}</span>`
          : provided(cfg['NL (Da)']) ? `<span class="tgr-spec">NL ${esc(cfg['NL (Da)'])}</span>` : '',
      ].join('');
    }

    function renderRail() {
      const item = t => `<button type="button" class="tgr-t ${t.isIstd ? 'tgr-t-istd' : ''}" data-target="${esc(t.label)}" aria-current="${t.label === state.target}" data-hint="${esc(t.label)}\n${t.isIstd ? 'ISTD，' : ''}計入 ${t.counted}/${t.total}">
        <span class="tgr-name">${nameHtml(t.label)}</span>${t.isIstd ? '' : `<span class="tgr-share"><i style="width:${t.total ? t.counted / t.total * 100 : 0}%"></i></span>`}
        <span class="tgr-frac">${t.counted}/${t.total}</span></button>`;
      rail.innerHTML = railSections.map(([title, list]) =>
        `${railSections.length > 1 ? `<h2>${title}</h2>` : ''}${list.map(item).join('')}`).join('');
      if (attention.length > 1) {
        const next = document.createElement('button');
        next.type = 'button';
        next.className = 'tgr-next';
        next.dataset.action = 'next-look';
        next.textContent = '下一筆 →';
        next.setAttribute('aria-label', '下一筆需先看');
        const heading = document.createElement('div');
        heading.className = 'tgr-queue';
        if (rail.firstElementChild.matches('h2')) heading.append(rail.firstElementChild);
        heading.append(next);
        rail.prepend(heading);
      }
    }

    function renderSamples() {
      const entry = loaded.get(state.target), target = targetOf.get(state.target);
      if (!entry?.model) {
        const retry = entry?.error ? '<button type="button" data-action="reload">重試</button>' : '';
        samples.innerHTML = `<header class="tgr-s-head"><div class="tgr-s-title"><h1>${esc(target.label)}</h1></div></header>
          <p class="tgr-empty" role="status"><span>${esc(entry?.error || '讀取中…')}</span>${retry}</p>`;
        return;
      }
      const m = entry.model, half = thumbHalf(m);
      const tops = {top: sharedTop(m, half, s => s), istdTop: sharedTop(m, half, s => s.istd)};
      const widest = Math.max(1, ...m.samples.map(s => s.area || 0));
      const chip = m.focus.length ? `<button type="button" class="tgr-chip" data-action="look" aria-pressed="${state.onlyLook}">${FOCUS_QUESTION[m.focusKind] || '有疑點'} · ${m.focus.length}</button>` : '';
      const unknown = m.unknown ? `<span class="tgr-unknown">${m.unknown} 筆未記錄判定</span>` : '';
      const first = new Set(lookFirst(m));
      const rowHtml = s => {
        const picture = s.curve && s.ref !== null ? thumb(m, s, half, tops)
          : s.area !== null ? `<i class="tgr-bar" style="width:${Math.max(2, s.area / widest * 100).toFixed(1)}%"></i>` : '';
        const doubts = doubted(s);
        const label = rowNames.get(s.title) || s.title;
        const tip = [label !== s.title && s.title, ...doubts].filter(Boolean).join('\n');
        return `<button type="button" class="tgr-row ${s.counted === true ? '' : 'tgr-off'} ${doubts.length || first.has(s.name) ? 'tgr-doubt' : ''}" data-sample="${esc(s.name)}" aria-current="${s.name === state.sample}" data-hint="${esc(tip)}" aria-label="${esc(s.title)} ${valueText(s)}">
          <span class="tgr-name">${nameHtml(label)}</span>
          <span class="tgr-r-thumb">${picture}</span><span class="tgr-r-value">${valueText(s)}</span></button>`;
      };
      const sections = m.groups.map(([name, list]) => [name, list.filter(s => inScope(m, s))]).filter(([, list]) => list.length);
      const hadFocus = samples.contains(document.activeElement), scroll = samples.scrollTop;
      samples.innerHTML = `<header class="tgr-s-head">
          <div class="tgr-s-title"><h1>${esc(m.label)}</h1>${chip}${unknown}</div>
          <p class="tgr-method">${methodHtml(m.cfg)}</p>
        </header>
        <div class="tgr-s-list">${sections.map(([name, list]) =>
          `<div>${m.groups.length > 1 ? `<h2 class="tgr-group">${esc(name || '未分組')} · <span>${list.length}</span>${leftOut.has(name) ? ' · 未納入統計' : ''}</h2>` : ''}${list.map(rowHtml).join('')}</div>`).join('')}</div>`;
      samples.querySelector('.tgr-s-head').append(search);
      if (search.value) filterSamples(m);
      samples.scrollTop = scroll;
      if (hadFocus) samples.querySelector('.tgr-row[aria-current="true"]')?.focus({preventScroll: true});
    }

    function filterSamples(m) {
      const shown = new Set(visible(m).map(s => s.name));
      for (const group of samples.querySelectorAll('.tgr-s-list > div')) {
        let count = 0;
        for (const row of group.querySelectorAll('.tgr-row')) {
          row.hidden = !shown.has(row.dataset.sample);
          if (!row.hidden) count++;
        }
        group.hidden = !count;
        const label = group.querySelector('h2 span');
        if (label) label.textContent = count;
      }
    }

    search.addEventListener('input', () => {
      const m = model();
      if (!m) return;
      filterSamples(m);
      samples.scrollTop = 0;
      settle();
      selectSample(state.sample);
    });
    search.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      samples.querySelector('.tgr-row[aria-current="true"]')?.focus();
    });

    const BIG = {top: 26, gap: 32, bottom: 28};
    function sizeChart(figure) {
      const em = parseFloat(getComputedStyle(document.documentElement).fontSize) / 16;
      const stacked = getComputedStyle(root).gridTemplateColumns.split(' ').length === 1;
      const room = stacked ? window.innerHeight * 0.6 : detail.clientHeight;
      const targetHeight = Math.round(Math.max(170, (room - 215 * em) / (1 + ISTD_SHARE)));
      Object.assign(BIG, {em, width: Math.max(320, figure.clientWidth), left: 66 * em, right: 14 * em, targetHeight, istdHeight: Math.round(targetHeight * ISTD_SHARE)});
    }
    function chartRange(m, s) {
      if (state.zoom) return state.zoom;
      const times = s.curve.rt, centre = m.shared && s.rt !== null ? s.rt : s.ref;
      if (state.view === 'range' || centre === null) return [times[0], times[times.length - 1]];
      const half = m.shared ? 1 : halfWindow(m);
      return [centre - half, centre + half];
    }
    function cutLabel(times, line, a, b, x, apex, y) {
      let top = a;
      for (let i = a; i < b; i += 1) if (line[i] > line[top]) top = i;
      const {em, width, left, right} = BIG, wide = 78 * em, clear = 42 * em, at = x(times[top]);
      const from = at > apex ? Math.max(apex + clear, Math.min(at - wide / 2, width - right - wide)) : Math.min(apex - clear - wide, Math.max(left, at - wide / 2));
      return `<text class="tgr-cut" x="${from}" y="${y}">↑ ${scientific(line[top])}</text>`;
    }
    function bigChart(m, s) {
      const [lo, hi] = chartRange(m, s), {em, width, left, right, top, targetHeight, gap, istdHeight, bottom} = BIG;
      const istd = s.istd?.curve ? s.istd : null;
      const height = top + targetHeight + (istd ? gap + istdHeight : 0) + bottom, inner = width - left - right;
      const x = rt => left + (rt - lo) / (hi - lo) * inner;
      const step = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10].find(v => (hi - lo) / v <= Math.max(4, Math.floor(width / (90 * em)))) || 10;
      const ticks = [];
      for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) ticks.push(v);
      plot = {lo, hi, x, panels: [], scans: false, gaps: false};
      const panel = (result, base, tall, kind, label) => {
        const curve = result.curve, times = curve.rt, line = drawn(curve), [a, b] = span(times, lo, hi);
        const signal = Math.max(peak(line, a, b), peak(curve.raw, a, b));
        const inside = span(times, result.start, result.end), own = Math.max(peak(line, ...inside), peak(curve.raw, ...inside));
        const cut = counted(result) && !state.zoom && state.view === 'near' && own > 0 && signal > own * 1.5;
        const ceiling = Math.max(cut ? own : signal, 1), clip = `tgr-clip-${kind}`;
        const y = value => base - Math.max(0, value) / ceiling * (tall - 12);
        let marks = '';
        for (const fraction of signal ? [0, 0.5, 1] : [0]) {
          const at = y(ceiling * fraction);
          marks += `<line class="tgr-grid" x1="${left}" x2="${width - right}" y1="${at}" y2="${at}"/>`;
          if (fraction !== 0.5) marks += `<text x="${left - 8}" y="${at + 4 * em}" text-anchor="end">${fraction ? scientific(ceiling) : '0'}</text>`;
        }
        for (const v of ticks) marks += `<line class="tgr-grid" x1="${x(v)}" x2="${x(v)}" y1="${base}" y2="${base + 4}"/>`;
        for (const [from, to] of [[lo, Math.min(hi, times[0])], [Math.max(lo, times[times.length - 1]), hi]]) {
          if (to - from <= (hi - lo) / inner) continue;
          marks += `<rect class="tgr-gap" x="${x(from)}" y="${base - tall + 12}" width="${x(to) - x(from)}" height="${tall - 12}"/>`;
          plot.gaps = true;
        }
        if (result.start !== null && result.end >= lo && result.start <= hi) {
          const [from, to] = span(times, Math.max(lo, result.start), Math.min(hi, result.end));
          marks += `<path class="${kind === 'istd' ? 'tgr-istd-fill' : 'tgr-fill'}" d="${filled(times, line, from, to, x, y, base)}"/>`;
        }
        if (cut) marks += `<clipPath id="${clip}"><rect x="${left}" y="${base - tall + 6}" width="${inner}" height="${tall}"/></clipPath>`;
        marks += `<path class="${kind === 'istd' ? 'tgr-istd-line tgr-own' : 'tgr-line'}"${cut ? ` clip-path="url(#${clip})"` : ''} d="${path(times, line, a, b, x, y)}"/>`;
        if (cut) marks += cutLabel(times, line, a, b, x, x(result.rt ?? (result.start + result.end) / 2), base - tall + 2);
        if (b - a <= inner / 2) {
          let dots = '';
          for (let i = a; i < b; i += 1) if (curve.raw[i] <= ceiling) dots += `M${x(times[i]).toFixed(1)} ${y(curve.raw[i]).toFixed(1)}h0`;
          marks += `<path class="tgr-dots" d="${dots}"/>`;
          plot.scans = true;
        }
        if (result.rt !== null && result.rt >= lo && result.rt <= hi) {
          marks += `<text class="${kind === 'istd' ? 'tgr-ref-label' : 'tgr-apex-label'}" x="${x(result.rt) + (kind === 'istd' ? 5 : -5)}" y="${base - tall + 2}" text-anchor="${kind === 'istd' ? 'start' : 'end'}">${formatRt(result.rt)}</text>`;
        }
        if (!signal) marks += `<text x="${left + inner / 2}" y="${base - tall / 2}" text-anchor="middle">此範圍沒有訊號</text>`;
        if (label) marks += `<text class="tgr-panel-label" x="${left}" y="${base - tall - 12 * em}">${esc(label)}</text>`;
        plot.panels.push({times, raw: curve.raw, a, b, y: value => y(Math.min(value, ceiling)), base, tall});
        return `<g class="${result.counted === true ? '' : 'tgr-off'} ${m.isIstd ? 'tgr-as-istd' : ''}">${marks}</g>`;
      };
      const targetBase = top + targetHeight;
      let marks = panel(s, targetBase, targetHeight, 'target', '');
      if (istd) {
        const istdBase = targetBase + gap + istdHeight;
        const label = ['ISTD', istd.counted === true ? `面積 ${area(istd.area)}` : stateText(istd), ...istd.look].join(' · ');
        marks += panel(istd, istdBase, istdHeight, 'istd', label);
        if (istd.rt !== null && istd.rt >= lo && istd.rt <= hi) marks += `<line class="tgr-ref" x1="${x(istd.rt)}" x2="${x(istd.rt)}" y1="${top + 4}" y2="${istdBase}"/>`;
      }
      const axis = height - bottom, digits = step < 0.1 || step === 0.25 ? 2 : step < 1 ? 1 : 0;
      for (const v of ticks) if (x(v) - left >= 14 * em) marks += `<text x="${x(v)}" y="${axis + 16 * em}" text-anchor="middle">${v.toFixed(digits)}</text>`;
      marks += `<text x="${left - 8}" y="${axis + 16 * em}" text-anchor="end">min</text>`
        + `<rect class="tgr-brush" y="${top}" height="${axis - top}" width="0" visibility="hidden"/>`
        + `<g class="tgr-hover" visibility="hidden"><line class="tgr-cursor" y1="${top}" y2="${axis}"/><circle class="tgr-cursor-dot" r="3.5"/><rect class="tgr-readout-bg" height="${16 * em}" rx="3"/><text class="tgr-readout"></text></g>`;
      return `<svg viewBox="0 0 ${width} ${height}" tabindex="0" role="img" aria-label="${esc(s.title)} ${esc(m.label)} XIC；左右鍵讀取原始 scan">${marks}</svg>`;
    }

    function facts(pairs) {
      return `<dl>${pairs.map(([label, value, text]) => `<dt>${esc(label)}</dt><dd${text ? ' class="tgr-text"' : ''}>${esc(value)}</dd>`).join('')}</dl>`;
    }
    function savedFacts(result, istdCfg = null) {
      return facts([
        ...(provided(istdCfg?.['m/z']) ? [['m/z', istdCfg['m/z']]] : []),
        ['峰頂 RT', result.rt === null ? 'ND' : `${formatScanRt(result.rt)} min`],
        ['積分範圍', result.start === null ? 'ND' : `${formatScanRt(result.start)} – ${formatScanRt(result.end)} min`],
        ['面積', exact(result.area, 2)],
        ...(istdCfg ? [['依據', result.basis || '—', true], ['疑點', result.doubts || '—', true]] : []),
      ]);
    }
    function evidenceTable(records, fields) {
      const cell = value => esc(EVIDENCE_STATUS[value] || (provided(value) ? typeof value === 'number' ? value.toLocaleString('en-US', {maximumFractionDigits: 4}) : value : '未提供'));
      return `<div class="tgr-table-scroll"><table><tr>${fields.map(([, label, numeric]) => `<th${numeric ? ' class="num"' : ''}>${label}</th>`).join('')}</tr>${
        records.map(record => `<tr>${fields.map(([key, , numeric]) => `<td${numeric ? ' class="num"' : ''}>${cell(record[key])}</td>`).join('')}</tr>`).join('')}</table></div>`;
    }
    function methodFacts(m) {
      const cfg = m.cfg, ions = m.deltaIons;
      const settings = [
        ['NL (Da)', cfg['NL (Da)']],
        ['NL 容差 warn / max (ppm)', provided(cfg['NL ppm warn']) || provided(cfg['NL ppm max'])
          ? `${provided(cfg['NL ppm warn']) ? cfg['NL ppm warn'] : '未提供'} / ${provided(cfg['NL ppm max']) ? cfg['NL ppm max'] : '未提供'}` : null],
        ['樣本適用範圍', cfg['Sample applicability']],
      ].filter(([, value]) => provided(value));
      let html = settings.length ? `<section><h3>方法設定</h3>${facts(settings.map(([label, value]) => [label, value, true]))}</section>` : '';
      if (ions.length) {
        html += `<section><h3>Delta Mass 伴隨離子</h3>${facts([
          ['基準離子', '目標 m/z（定量）', true],
          ...ions.map(ion => [ion.Position, `Δm/z ${Number(ion['Delta m/z']) > 0 ? '+' : ''}${ion['Delta m/z']} · 強度比範圍 ${ion['Ratio Min']}–${ion['Ratio Max']}（只記錄，不淘汰）${ion['Compare Shape'] === 'TRUE' ? ' · 比對峰形' : ''}`, true]),
          ['m/z 容差 (ppm)', ions[0]['m/z Tolerance ppm'], true], ['共洗脫容差下限 (s)', ions[0]['Apex Floor sec'], true], ['最低峰形 r', ions[0]['Min Shape r'], true],
        ].map(([label, value, text]) => [label, provided(value) ? value : '未提供', text]))}</section>`;
      }
      return html;
    }
    function sampleEvidence(m, s) {
      const conditions = m.methodEvidence.filter(record => record.SampleName === s.name);
      const pairing = m.deltaEvidence.filter(record => record.SampleName === s.name);
      let html = '';
      if (conditions.length) {
        html += `<section class="tgr-evidence"><h3>特異性條件結果 · ${conditions.some(record => record.Combine === 'any') ? '任一符合' : '全部符合'}</h3>${evidenceTable(conditions,
          [['Candidate', '候選'], ['Candidate RT', '候選峰 RT', true], ['Selected', '已選'], ['Method Accepted', '方法符合'], ['Condition', '條件編號'], ['Condition Label', '條件'], ['Status', '結果'], ['Reason', '說明']])}</section>`;
      }
      if (pairing.length) {
        html += `<section class="tgr-evidence"><h3>Delta Mass 配對明細</h3>${evidenceTable(pairing,
          [['Candidate RT', '候選峰 RT', true], ['Condition', '條件'], ['Pattern Status', '配對'], ['Position', '位置'], ['Expected m/z', '查詢 m/z', true], ['Height Ratio to Quant', '相對基準離子強度', true], ['Ratio Status', '比例參考'], ['Shape r', '峰形 r', true], ['Reason', '原因']])}</section>`;
      }
      return html;
    }

    function renderDetail() {
      const m = model(), s = m && current(m);
      plot = reading = null;
      more.hidden = !s;
      if (!s) {
        body.innerHTML = m ? `<p class="tgr-empty">${search.value ? '找不到符合的樣本，請修改或清除搜尋。' : '沒有樣本。'}</p>` : '';
        return;
      }
      const mark = label => s.look.includes(label) ? `<b>${esc(label)}</b>` : esc(label);
      const reason = [
        s.basis ? mark(s.basis) : '', s.look.filter(label => label !== s.basis).map(mark).join('、'),
        s.istd?.look.length ? `<b>ISTD ${esc(s.istd.look.join('、'))}</b>` : '',
      ].filter(Boolean).join(' · ');
      const head = `<header class="tgr-d-head"><h2${s.title.length > 24 ? ' class="tgr-long"' : ''}>${nameHtml(s.title)}</h2><span class="tgr-d-value ${s.counted === true ? '' : 'tgr-off'}">${valueText(s)}</span><p class="tgr-reason">${reason}</p></header>`;
      if (s.curve) {
        body.innerHTML = `${head}<div class="tgr-chart-tools"></div><figure></figure>`;
        const figure = body.querySelector('figure');
        sizeChart(figure);
        figure.innerHTML = bigChart(m, s);
        const view = (name, text) => `<button type="button" data-view="${name}" aria-pressed="${!state.zoom && state.view === name}">${text}</button>`;
        const reset = state.zoom ? '<button type="button" data-action="reset-zoom">還原縮放</button>' : '';
        body.querySelector('.tgr-chart-tools').innerHTML = `${plot.scans ? '<span><i class="tgr-legend-dot"></i>原始 scan</span>' : ''}${plot.gaps ? '<span><i class="tgr-legend-gap"></i>分析未擷取</span>' : ''}<span class="tgr-seg">${reset}${view('near', '峰附近')}${view('range', '擷取範圍')}</span>`;
      } else {
        body.innerHTML = `${head}<p class="tgr-empty">${esc(m.noCurves)}</p>`;
      }
      more.open = state.moreOpen || !s.curve;
      more.lastElementChild.innerHTML = `<div class="tgr-more-grid"><section><h3>${esc(m.label)}</h3>${savedFacts(s)}</section>
        ${s.istd ? `<section><h3>ISTD ${esc(m.pair)}</h3>${savedFacts(s.istd, m.pairCfg || {})}</section>` : ''}${methodFacts(m)}</div>${sampleEvidence(m, s)}`;
    }

    function settle() {
      const m = model();
      if (!m) return;
      const list = visible(m), first = lookFirst(m);
      const listed = name => list.some(s => s.name === name) ? name : null;
      const asked = list.filter(s => first.includes(s.name));
      const measured = asked.find(s => s.counted === true) || asked.find(s => s.area !== null) || asked[0];
      state.sample = listed(state.wanted) || (search.value && listed(state.sample)) || (state.entering && measured?.name)
        || listed(state.sample) || (list.find(s => s.counted === true) || list[0])?.name || null;
      state.wanted = null;
      state.entering = false;
    }
    function reveal(box, el) {
      if (!el) return;
      const frame = box.getBoundingClientRect(), at = el.getBoundingClientRect();
      const top = frame.top + (box.querySelector('.tgr-s-head, .tgr-queue')?.offsetHeight || 0);
      if (at.top < top) box.scrollTop -= top - at.top;
      else if (at.bottom > frame.bottom) box.scrollTop += at.bottom - frame.bottom;
      if (at.left < frame.left) box.scrollLeft -= frame.left - at.left;
      else if (at.right > frame.right) box.scrollLeft += at.right - frame.right;
    }
    const revealSample = () => reveal(samples, samples.querySelector('.tgr-row[aria-current="true"]'));
    function renderTargets() {
      const hadFocus = rail.contains(document.activeElement);
      const onNext = document.activeElement?.matches('.tgr-next');
      renderRail();
      const chosen = rail.querySelector('.tgr-t[aria-current="true"]');
      if (hadFocus) (onNext ? rail.querySelector('.tgr-next') : chosen)?.focus({preventScroll: true});
      reveal(rail, chosen);
    }
    function renderAll() {
      clearTimeout(waiting);
      if (state.entering) samples.scrollTop = 0;
      settle();
      renderTargets();
      renderSamples();
      renderDetail();
      revealSample();
      host.onPosition?.({target: state.target, sample: model() ? state.sample : state.wanted});
    }
    function load(label) {
      const entry = {model: null, error: ''};
      loaded.set(label, entry);
      host.loadTarget(label).then(item => { entry.model = buildModel(targetOf.get(label), item); },
        error => { entry.error = error.message; }).then(() => {
        if (!destroyed && loaded.get(label) === entry && state.target === label) renderAll();
      });
    }
    function selectTarget(label, sample = null) {
      if (!targetOf.has(label)) return;
      const changed = label !== state.target;
      state.target = label;
      if (changed) Object.assign(state, {onlyLook: false, zoom: null, entering: true, wanted: null});
      if (sample) state.wanted = sample;
      if (!loaded.has(label) || loaded.get(label).model?.lacksCurves) load(label);
      const entry = loaded.get(label);
      if (entry.model || entry.error) return renderAll();
      renderTargets();
      clearTimeout(waiting);
      waiting = setTimeout(renderAll, LOADING_NOTICE_MS);
    }
    function selectSample(name) {
      state.sample = name;
      state.zoom = null;
      samples.querySelector('.tgr-row[aria-current="true"]')?.setAttribute('aria-current', 'false');
      if (name) samples.querySelector(`[data-sample="${CSS.escape(name)}"]`)?.setAttribute('aria-current', 'true');
      renderDetail();
      revealSample();
      host.onPosition?.({target: state.target, sample: name});
    }
    function moveSample(step) {
      const m = model();
      if (!m) return;
      const list = visible(m), index = list.findIndex(s => s.name === state.sample);
      const next = list[Math.min(list.length - 1, Math.max(0, index + step))];
      if (next && next.name !== state.sample) selectSample(next.name);
    }
    function moveTarget(step) {
      const next = railOrder[railOrder.indexOf(state.target) + step];
      if (next) selectTarget(next);
    }

    function showReading(index, panel = 0) {
      const svg = body.querySelector('figure svg'), hover = svg?.querySelector('.tgr-hover'), at = plot?.panels[panel];
      if (!hover || !at || at.a >= at.b) return;
      const i = Math.min(at.b - 1, Math.max(at.a, index)), cx = plot.x(at.times[i]);
      reading = {panel, index: i};
      hover.setAttribute('visibility', 'visible');
      const [line, dot, box, text] = hover.children;
      line.setAttribute('x1', cx); line.setAttribute('x2', cx);
      dot.setAttribute('cx', cx); dot.setAttribute('cy', at.y(at.raw[i]));
      text.textContent = `${formatScanRt(at.times[i])} min · ${scientific(at.raw[i])}`;
      const wide = text.getComputedTextLength() + 12, edge = BIG.width - BIG.right - wide, baseline = at.base - at.tall - 8;
      text.setAttribute('x', edge + 6); text.setAttribute('y', baseline);
      box.setAttribute('x', edge); box.setAttribute('y', baseline - 12 * BIG.em); box.setAttribute('width', wide);
    }
    function hideReading() {
      reading = null;
      body.querySelector('.tgr-hover')?.setAttribute('visibility', 'hidden');
    }
    function pointerAt(event) {
      const svg = body.querySelector('figure svg'), box = svg.getBoundingClientRect(), scale = BIG.width / box.width;
      const px = Math.min(BIG.width - BIG.right, Math.max(BIG.left, (event.clientX - box.left) * scale));
      const rt = plot.lo + (px - BIG.left) / (BIG.width - BIG.left - BIG.right) * (plot.hi - plot.lo);
      const below = (event.clientY - box.top) * scale > BIG.top + BIG.targetHeight + BIG.gap / 2;
      return {svg, px, rt, panel: below && plot.panels[1] ? 1 : 0};
    }
    function nearestScan(at, rt) {
      let best = at.a;
      for (let i = at.a; i < at.b; i += 1) if (Math.abs(at.times[i] - rt) < Math.abs(at.times[best] - rt)) best = i;
      return best;
    }

    const stop = new AbortController(), signal = stop.signal;
    root.addEventListener('click', event => {
      const el = event.target.closest('button');
      if (!el) return;
      if (el.dataset.action === 'next-look') {
        const at = attention.findIndex(item => item.target === state.target && item.sample === (state.wanted || state.sample));
        const next = attention[(at + 1) % attention.length];
        if (search.value) search.value = '';
        if (next.target === state.target && model()) {
          filterSamples(model());
          selectSample(next.sample);
        }
        else selectTarget(next.target, next.sample);
        rail.querySelector('.tgr-next')?.focus({preventScroll: true});
      } else if (el.dataset.target) {
        selectTarget(el.dataset.target);
        rail.querySelector('.tgr-t[aria-current="true"]')?.focus({preventScroll: true});
      } else if (el.dataset.sample) {
        selectSample(el.dataset.sample);
        samples.querySelector('.tgr-row[aria-current="true"]')?.focus({preventScroll: true});
      } else if (el.dataset.view || el.dataset.action === 'reset-zoom') {
        if (el.dataset.view) state.view = el.dataset.view;
        state.zoom = null;
        renderDetail();
        body.querySelector(`[data-view="${state.view}"]`)?.focus({preventScroll: true});
      } else if (el.dataset.action === 'look') {
        search.value = '';
        state.onlyLook = !state.onlyLook;
        renderAll();
        samples.querySelector('.tgr-chip')?.focus({preventScroll: true});
      } else if (el.dataset.action === 'reload') {
        load(state.target);
        renderAll();
      }
    });
    more.firstElementChild.addEventListener('click', () => { state.moreOpen = !more.open; });

    document.addEventListener('keydown', event => {
      const el = event.target;
      if (!root.checkVisibility() || document.querySelector('dialog[open], :popover-open')
        || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey
        || el.closest?.('input, textarea, select, summary, [contenteditable]')) return;
      const inChart = Boolean(el.closest?.('figure svg')), inRail = rail.contains(el);
      const step = {ArrowUp: -1, ArrowDown: 1, ArrowLeft: -1, ArrowRight: 1}[event.key];
      if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        event.preventDefault();
        if (inRail) {
          moveTarget(step);
          rail.querySelector('.tgr-t[aria-current="true"]')?.focus({preventScroll: true});
        } else {
          moveSample(step);
          (inChart ? body.querySelector('figure svg') : samples.querySelector('.tgr-row[aria-current="true"]'))?.focus({preventScroll: true});
        }
      } else if (step && inChart && plot) {
        event.preventDefault();
        const at = plot.panels[0];
        if (reading) showReading(reading.index + step, reading.panel);
        else showReading(at.raw.reduce((best, value, i) => i >= at.a && i < at.b && value > at.raw[best] ? i : best, at.a));
      } else if (step && !root.contains(el) && !el.contains(root)) {
        return;
      } else if (event.key === 'ArrowLeft') {
        rail.querySelector('.tgr-t[aria-current="true"]')?.focus();
      } else if (event.key === 'ArrowRight') {
        samples.querySelector('.tgr-row[aria-current="true"]')?.focus();
      } else if (event.key === 'Escape' && (reading || state.zoom)) {
        event.preventDefault();
        if (reading) return hideReading();
        state.zoom = null;
        renderDetail();
      }
    }, {signal});

    body.addEventListener('pointerdown', event => {
      if (!event.target.closest('figure svg') || event.button !== 0 || !plot) return;
      drag = pointerAt(event);
      drag.svg.setPointerCapture(event.pointerId);
    });
    body.addEventListener('pointermove', event => {
      if ((!event.target.closest('figure svg') && !drag) || !plot) return;
      const at = pointerAt(event);
      if (drag) {
        const brush = at.svg.querySelector('.tgr-brush');
        brush.setAttribute('visibility', 'visible');
        brush.setAttribute('x', Math.min(drag.px, at.px));
        brush.setAttribute('width', Math.abs(at.px - drag.px));
        return hideReading();
      }
      showReading(nearestScan(plot.panels[at.panel], at.rt), at.panel);
    });
    body.addEventListener('pointerup', event => {
      if (!drag || !plot) return;
      const at = pointerAt(event), from = drag;
      drag = null;
      at.svg.querySelector('.tgr-brush').setAttribute('visibility', 'hidden');
      if (Math.abs(at.px - from.px) < 8 || from.rt === at.rt) return;
      state.zoom = [Math.min(from.rt, at.rt), Math.max(from.rt, at.rt)];
      renderDetail();
    });
    body.addEventListener('pointercancel', () => {
      drag?.svg.querySelector('.tgr-brush')?.setAttribute('visibility', 'hidden');
      drag = null;
    });
    body.addEventListener('pointerleave', hideReading, true);
    body.addEventListener('focusout', event => { if (event.target.closest?.('figure svg')) hideReading(); });

    function fit() {
      const box = root.getBoundingClientRect();
      if (!box.width) return;
      let below = 0;
      for (let el = root.parentElement; el && el !== document.documentElement; el = el.parentElement) {
        const style = getComputedStyle(el);
        below += parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth) + parseFloat(style.marginBottom);
      }
      root.style.setProperty('--tgr-top', `${Math.round(box.top + window.scrollY + below)}px`);
    }
    let chartWidth = 0, chartHeight = 0;
    const observer = new ResizeObserver(() => {
      fit();
      if (detail.clientWidth === chartWidth && detail.clientHeight === chartHeight) return;
      chartWidth = detail.clientWidth;
      chartHeight = detail.clientHeight;
      if (chartWidth) renderDetail();
    });
    observer.observe(detail);
    observer.observe(document.body);

    fit();
    selectTarget(targetOf.has(host.position?.target) ? host.position.target : railOrder[0], host.position?.sample || null);

    return {
      select: selectTarget,
      destroy() {
        destroyed = true;
        clearTimeout(waiting);
        stop.abort();
        observer.disconnect();
        root.remove();
      },
    };
  }

  window.XicInspectorTargeted = Object.freeze({mountReview});
})();
