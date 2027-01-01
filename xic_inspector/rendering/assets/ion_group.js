(() => {
  const svgNS = 'http://www.w3.org/2000/svg';
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  const mark = (tag, attributes, text) => {
    const element = document.createElementNS(svgNS, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const number = value => value == null ? '—' : Number(value.toPrecision(7)).toLocaleString('en-US');
  const mz4 = value => value.toFixed(4);
  const rawIntensity = value => value.toLocaleString('en-US', {maximumSignificantDigits: 9});
  const precursorBasis = source => ({parent_ms1:'parent MS1', scan_precursor:'scan precursor', scan_monoisotopic:'monoisotopic precursor'}[source] || source);
  const percent = ratio => {
    const value = ratio * 100;
    return value.toLocaleString('en-US', {maximumFractionDigits: value > 0 && value < 10 ? 1 : 0});
  };
  const massError = value => {
    const mda = value * 1000;
    return `${Math.abs(mda) < 0.05 ? '' : mda > 0 ? '+' : '−'}${Math.abs(mda).toFixed(1)} mDa`;
  };
  const color = index => `var(--dm-series-${Math.min(index + 1, 4)})`;
  const dash = index => index === 0 ? '' : index === 1 ? '7 4' : index === 2 ? '2 3' : `${index * 3} 4 2 4`;
  const positionName = (saved, label) => {
    const name = label.toLowerCase();
    if (name === 'base' || name === 'light') return 'BASE';
    const plus = /^plus[_ ](.+)$/i.exec(label);
    if (plus) return `PLUS ${plus[1]}`;
    if (name === 'heavy') {
      const position = saved.positions.find(p => p.label === label);
      return position?.delta_da != null ? `PLUS ${number(position.delta_da)}` : 'PLUS';
    }
    return label;
  };
  const nlStatus = status => ({supported:'有支持', no_match:'未見支持', no_ms2:'無相關 MS2', no_spectrum:'缺少 spectrum', incomplete:'讀取不完整', no_peak_bounds:'缺少峰範圍', ambiguous:'峰歸屬不明', unresolved:'前驅或歸屬未確認'}[status] || status);
  const envelopeReason = (reason, saved) => {
    const [code, positions] = (reason || '').split(':');
    const text = {missing_position:'缺少位置',no_trace:'沒有 XIC',rt_grid_mismatch:'四位置 scan 時間不一致',invalid_observations:'觀測資料無效',insufficient_background:'背景區間資料不足',no_base_signal:'base 沒有淨訊號',nonpositive_core:'核心淨訊號不大於零',mass_below_model:'超出模型範圍'}[code] || code;
    return positions ? `${text}：${positions.split(',').map(p => positionName(saved,p)).join(', ')}` : text;
  };
  const rejectText = saved => {
    const reason = {partner_not_confirmed_in_raw:'RAW 補量未通過',discriminating_shape_below_threshold:'峰形相關未達標',apex_out_of_range:'峰頂時間差超限'}[saved.reject_reason];
    return reason ? `未通過 · ${reason}` : saved.reject_reason ? `${saved.status} · ${saved.reject_reason}` : saved.status;
  };
  const swatch = (index, width = 22) => {
    const svg = mark('svg', {viewBox:`0 0 ${width} 10`, width, height:10, class:'dm-swatch', 'aria-hidden':'true'});
    svg.append(mark('line', {x1:0, x2:width, y1:5, y2:5, stroke:color(index), 'stroke-width':2.2, 'stroke-dasharray':dash(index)}));
    return svg;
  };
  function table(headers, rows) {
    const wrap = node('div', undefined, 'table-scroll'), result = node('table', undefined, 'sample-table dm-table');
    const head = node('tr'); headers.forEach(label => head.append(node('th', label)));
    const thead = node('thead'); thead.append(head); result.append(thead);
    const body = node('tbody');
    for (const values of rows) {
      const row = node('tr');
      values.forEach(value => row.append(node('td', value)));
      body.append(row);
    }
    result.append(body); wrap.append(result); return wrap;
  }
  function nearest(values, target) {
    let lo = 0, hi = values.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (values[mid] < target) lo = mid; else hi = mid; }
    return Math.abs(values[lo] - target) <= Math.abs(values[hi] - target) ? lo : hi;
  }
  function distanceToLine(points, at) {
    let least = Infinity;
    for (let i = 0; i < points.length; i++) {
      const a = points[Math.max(0, i - 1)], b = points[i], dx = b.x - a.x, dy = b.y - a.y;
      const along = Math.max(0, Math.min(1, ((at.x - a.x) * dx + (at.y - a.y) * dy) / (dx * dx + dy * dy || 1)));
      least = Math.min(least, Math.hypot(at.x - a.x - along * dx, at.y - a.y - along * dy));
    }
    return least;
  }
  function mount(container, item, {renderXic, onRequestXic, reading}) {
    const saved = item.ion_group, root = node('section', undefined, 'dm-review');
    const labelFor = label => positionName(saved, label);
    root.tabIndex = -1;
    container.replaceChildren(root);
    root.addEventListener('change', event => event.stopPropagation());

    const head = node('div', undefined, 'dm-head');
    head.append(node('h2', `m/z ${mz4(saved.base_mz)} · ${saved.charge || 1}+ · ${saved.base_rt_apex_min.toFixed(2)} min`));
    if (saved.base_status === 'ambiguous') {
      head.append(node('span', '起點未定 · 顯示觸發峰', 'dm-badge dm-badge-warn'));
    } else if (saved.pt_hint) {
      const hint = saved.pt_hint === 'ambiguous' ? 'Pt 數未定' : `包絡偏向 ${saved.pt_hint}`;
      head.append(node('span', hint, 'dm-badge dm-badge-quiet'));
    }
    if (saved.status !== 'candidate') head.append(node('span', rejectText(saved), 'dm-badge dm-badge-warn'));
    const positions = saved.supporting_positions;
    if (positions != null && saved.ms2_answers.length && (positions.length || saved.ms2_answers.some(answer => answer.status === 'supported'))) {
      const message = positions.length ? "符合條件 · " + positions.join(" / ") : "尚未確認";
      head.append(node("span", message, "dm-badge dm-badge-" + (positions.length ? "ok" : "quiet")));
    }
    const answerButtons = new Map();
    for (const answer of saved.ms2_answers) {
      const opens = answer.matches.length > 0, supported = answer.status === 'supported';
      const tone = supported ? 'ok' : ['no_match', 'no_ms2'].includes(answer.status) ? 'quiet' : 'warn';
      const badge = node(opens ? 'button' : 'span', `${answer.tag.replaceAll('_', ' ')} ${supported ? '✓ ' : ''}${nlStatus(answer.status)}`, `dm-badge dm-badge-${tone}`);
      badge.dataset.nlAnswer = answer.status;
      if (opens) {
        badge.type = 'button';
        badge.setAttribute('aria-expanded', 'false');
        badge.addEventListener('click', () => activeAnswer === answer ? closeSupport() : showSupport(answer));
        answerButtons.set(answer, badge);
      }
      head.append(badge);
    }
    root.append(head);

    if (saved.can_read_xic) {
      if (onRequestXic) {
        const stage = node('div', undefined, 'dm-stage'), read = node('button', '讀取 XIC', 'primary dm-read-btn');
        read.type = 'button';
        read.dataset.idle = '';
        read.addEventListener('click', onRequestXic);
        stage.append(read);
        root.append(stage);
      }
      return {destroy() { root.remove(); }};
    }

    const apex = saved.base_rt_apex_min, fullWindow = [...saved.rt_window];
    const candidateWindow = (() => {
      const reach = saved.positions.map(p => p.peak_rt_window).filter(Boolean)
        .map(([start, end]) => Math.max(apex - start, end - apex)).sort((a, b) => a - b);
      if (!reach.length) return fullWindow;
      const radius = Math.max(.1, reach[(reach.length - 1) >> 1] * 1.3);
      return [Math.max(fullWindow[0], apex - radius), Math.min(fullWindow[1], apex + radius)];
    })();

    const chartArea = node('div', undefined, 'dm-chart-area');
    const chart = node('div', undefined, 'svg-container dm-xic');
    const range = node('button', undefined, 'dm-range');
    range.type = 'button';
    range.hidden = candidateWindow[0] <= fullWindow[0] && candidateWindow[1] >= fullWindow[1];
    range.addEventListener('click', () => {
      windowRange = windowRange === candidateWindow ? fullWindow : candidateWindow;
      draw();
    });
    chartArea.append(chart, range);
    root.append(chartArea);

    const envelope = saved.envelope, ratios = new Map();
    if (envelope?.status === 'available') {
      envelope.position_labels.forEach((label, i) => ratios.set(label, {
        observed: envelope.observed_relative[i], expected: envelope.expected_relative[i], reference: i === 0,
      }));
    } else if (envelope) {
      root.append(node('p', `Pt 比例無法比較：${envelopeReason(envelope.reason, saved)}`, 'dm-limitation'));
    }
    const pattern = node('div', undefined, 'dm-pattern');
    root.append(pattern);

    const ms2 = node('section', undefined, 'dm-ms2');
    ms2.hidden = true;
    const ms2Head = node('div', undefined, 'dm-ms2-head');
    const ms2Title = node('div', undefined, 'dm-ms2-title');
    const ms2Heading = node('h3', '', 'dm-nl-measurement');
    ms2Heading.tabIndex = -1;
    const ms2Meta = node('span', '', 'dm-ms2-meta num');
    ms2Title.append(ms2Heading, ms2Meta);
    const ms2Controls = node('div', undefined, 'dm-ms2-controls');
    const supportNav = node('div', undefined, 'dm-support-nav');
    const iconButton = (text, label, action, cls) => {
      const button = node('button', text, cls);
      button.type = 'button';
      button.setAttribute('aria-label', label);
      button.addEventListener('click', action);
      return button;
    };
    const previous = iconButton('‹', '上一筆支持', () => selectMatch(matchCursor - 1));
    const supportIndex = node('span', '', 'num');
    const next = iconButton('›', '下一筆支持', () => selectMatch(matchCursor + 1));
    supportNav.append(previous, supportIndex, next);
    ms2Controls.append(supportNav, iconButton('×', '關閉 MS2', closeSupport, 'dm-ms2-close'));
    ms2Head.append(ms2Title, ms2Controls);
    const spectrum = node('div', undefined, 'dm-spectrum');
    ms2.append(ms2Head, spectrum);
    root.append(ms2);

    if (saved.ms2_read_errors.length) {
      const failures = node('details', undefined, 'dm-errors');
      failures.append(node('summary', `${saved.ms2_read_errors.length} 筆 MS2 讀取錯誤`));
      failures.append(table(['Scan', '時間窗 (min)', '錯誤'], saved.ms2_read_errors.map(e => [String(e.scan_number), e.requested_rt_window.map(number).join('–'), e.message])));
      root.append(failures);
    }

    const tooltip = node('div', undefined, 'dm-tooltip num');
    tooltip.setAttribute('role', 'tooltip');
    tooltip.hidden = true;
    const liveStatus = node('output', '', 'sr-only');
    liveStatus.setAttribute('aria-live', 'polite');
    root.append(tooltip, liveStatus);

    const xicPresentation = {
      height: 280, coordinateData: true, pointLimit: 50,
      emptyMessage: '此候選沒有可用的 RAW XIC。',
      curveStyle: curve => ({stroke: color(curve.position_index), dash: dash(curve.position_index), width: 2}),
    };
    let windowRange = candidateWindow, width = 0, sticks = [];
    let hoverIndex = null, pinnedIndex = null, keyed = false;
    let activeAnswer = null, matchCursor = 0;

    const activeMatch = () => activeAnswer?.matches[matchCursor];
    const scanFor = match => saved.spectra.find(s => s.scan_number === match.scan_number);

    function applyFocus() {
      const focused = hoverIndex ?? pinnedIndex;
      const shownBound = focused ?? saved.positions.findIndex(p => p.label === activeMatch()?.position_label);
      const dims = label => focused != null && saved.positions[focused].label !== label;
      chart.querySelectorAll('polyline[data-position-label]').forEach(line => {
        const dim = dims(line.dataset.positionLabel);
        line.style.opacity = dim ? '0.38' : '0.94';
        line.style.strokeWidth = dim ? '1.5' : focused != null ? '2.6' : '';
      });
      chart.querySelectorAll('circle[data-position-label]').forEach(circle => {
        circle.style.opacity = dims(circle.dataset.positionLabel) ? '0.38' : '1';
      });
      chart.querySelectorAll('[data-dm-bound]').forEach(group => {
        group.style.display = Number(group.dataset.dmBound) === shownBound ? '' : 'none';
      });
      sticks.forEach((stick, i) => {
        stick.classList.toggle('is-dimmed', focused != null && focused !== i);
        stick.setAttribute('aria-pressed', String(pinnedIndex === i));
      });
    }

    function hover(index) {
      if (hoverIndex === index) return;
      hoverIndex = index;
      applyFocus();
    }

    function togglePin(index) {
      pinnedIndex = pinnedIndex === index ? null : index;
      applyFocus();
    }

    const stopEscape = reading.listenEscape(root, () => {
      if (keyed) clearReadout();
      else if (activeAnswer) closeSupport();
      else if (pinnedIndex != null) togglePin(pinnedIndex);
      else return false;
      return true;
    });

    function hideTooltip() {
      tooltip.hidden = true;
      keyed = false;
    }

    function clearReadout() {
      hideXicReadout();
      spectrum.querySelector('[data-spectrum-highlight]')?.style.setProperty('display', 'none');
      hover(null);
    }

    function showTooltip(nodes, near, {keep, announce, byKey = false} = {}) {
      tooltip.replaceChildren(...nodes);
      tooltip.hidden = false;
      keyed = byKey;
      reading.placeTooltip(tooltip, root, near, keep);
      if (announce !== undefined) liveStatus.textContent = announce;
    }

    function showTooltipAbove(nodes, target, byKey) {
      tooltip.replaceChildren(...nodes);
      tooltip.hidden = false;
      keyed = byKey;
      const host = root.getBoundingClientRect(), box = target.getBoundingClientRect(), size = tooltip.offsetWidth;
      const left = Math.max(host.left + 8, Math.min(host.right - size - 8, box.left + (box.width - size) / 2));
      const under = sticks.map(stick => stick.querySelector('g').getBoundingClientRect()).filter(bar => bar.left < left + size && bar.right > left);
      tooltip.style.left = `${left - host.left}px`;
      tooltip.style.top = `${Math.min(box.top, ...under.map(bar => bar.top)) - tooltip.offsetHeight - 8 - host.top}px`;
    }

    function drawPattern() {
      const left = 62, right = width - 26, slot = (right - left) / saved.positions.length;
      const values = saved.positions.map(p => p.feature_mz ?? p.expected_mz);
      const lowest = Math.min(...values), span = Math.max(...values) - lowest || 1, inset = (right - left) * .11;
      const spaced = values.map(value => left + inset + (value - lowest) / span * (right - left - 2 * inset));
      const crowded = [...spaced].sort((a, b) => a - b).some((x, i, all) => i && x - all[i - 1] < 104);
      const centers = crowded ? values.map((_, i) => left + slot * (i + .5)) : spaced;
      const stacked = slot < 104;
      const notes = saved.positions.map((p, i) => !item.curves[i]?.raw_rts.length ? '無曲線'
        : p.position_status && !['pass', 'detected'].includes(p.position_status) ? p.position_status : '');
      const top = 30, base = ratios.size ? 146 : 4, half = Math.min(12, (right - left) / 36);
      const labelY = base + (stacked ? 32 : 22), height = labelY + (notes.some(Boolean) ? 28 : 12);
      const highest = Math.max(1, ...[...ratios.values()].flatMap(r => [r.observed, r.expected]));
      const y = value => base - value / highest * (base - top);
      const svg = mark('svg', {viewBox:`0 0 ${width} ${height}`, role:'group', 'aria-label':ratios.size ? 'Pt 比例：實測與預期' : '離子組位置'});
      if (ratios.size) {
        svg.append(mark('text', {x:8, y:14, class:'plot-label'}, `${envelope.model} 比例`));
        svg.append(mark('path', {d:`M${left},${base}H${right}`, class:'plot-axis'}));
      }
      const lastRatio = saved.positions.findLastIndex(p => ratios.has(p.label));
      sticks = saved.positions.map((p, i) => {
        const x = centers[i], ratio = ratios.get(p.label), reach = Math.min(50, slot / 2), facts = [];
        if (ratio && !ratio.reference) facts.push(`比例 ${percent(ratio.observed)} · 預期 ${percent(ratio.expected)}`);
        if (p.feature_mz == null) facts.push('m/z 未實測');
        else if (p.delta_da != null && p.delta_da !== 0) facts.push(`m/z 誤差 ${massError(p.feature_mz - p.expected_mz)}`);
        const stick = mark('g', {class:'dm-stick', role:'button', tabindex:0, 'data-position-name':labelFor(p.label), 'aria-label':[labelFor(p.label), `m/z ${mz4(values[i])}`, ...facts].join('，')});
        const bar = mark('g', {});
        if (ratio) {
          const observed = y(ratio.observed), expected = y(ratio.expected);
          bar.append(mark('rect', {x:x - half, y:expected, width:half * 2, height:base - expected, class:'dm-stick-gap'}));
          bar.append(mark('rect', {x:x - half, y:observed, width:half * 2, height:base - observed, fill:color(i), class:'dm-stick-observed'}));
          if (observed < expected) bar.append(mark('line', {x1:x - half, x2:x + half, y1:expected, y2:expected, class:'dm-stick-halo'}));
          bar.append(mark('line', {x1:x - half - 9, x2:x + half + 9, y1:expected, y2:expected, class:'dm-stick-expected'}));
        }
        const text = stacked ? {x, 'text-anchor':'middle'} : {x:x - 17, 'text-anchor':'start'};
        const key = stacked ? {x1:x - 11, x2:x + 11, y1:base + 14, y2:base + 14} : {x1:x - 46, x2:x - 24, y1:labelY - 4, y2:labelY - 4};
        bar.append(mark('line', {...key, stroke:color(i), 'stroke-width':2.4, 'stroke-dasharray':dash(i)}));
        stick.append(
          mark('rect', {x:x - reach, y:0, width:reach * 2, height, fill:'transparent', class:'dm-stick-hit'}), bar,
          mark('text', {...text, y:labelY, class:p.feature_mz == null ? 'dm-stick-mz is-unmeasured' : 'dm-stick-mz'}, mz4(values[i])),
        );
        if (i === lastRatio) stick.append(mark('text', {x:x + half + 15, y:y(ratio.expected) + 4, class:'plot-label'}, '預期'));
        if (notes[i]) stick.append(mark('text', {...text, y:labelY + 16, class:'dm-stick-note'}, notes[i]));
        const show = () => {
          hover(i);
          showTooltipAbove([node('strong', labelFor(p.label)), ...facts.map(fact => node('span', fact))], bar, stick.matches(':focus-visible'));
        };
        const leave = () => { hover(null); hideTooltip(); };
        stick.addEventListener('pointerenter', show);
        stick.addEventListener('pointerleave', leave);
        stick.addEventListener('focus', show);
        stick.addEventListener('blur', leave);
        stick.addEventListener('click', () => togglePin(i));
        stick.addEventListener('keydown', event => {
          if (event.key !== 'Enter' && event.key !== ' ') return;
          event.preventDefault();
          togglePin(i);
        });
        svg.append(stick);
        return stick;
      });
      pattern.replaceChildren(svg);
    }

    function closeSupport() {
      answerButtons.get(activeAnswer)?.focus({preventScroll:true});
      activeAnswer = null;
      answerButtons.forEach(button => button.setAttribute('aria-expanded', 'false'));
      draw();
    }

    function showSupport(answer) {
      activeAnswer = answer;
      answerButtons.forEach((button, owner) => button.setAttribute('aria-expanded', String(owner === answer)));
      selectMatch(0);
      ms2.scrollIntoView({block:'nearest'});
      ms2Heading.focus({preventScroll:true});
    }

    function selectMatch(index) {
      matchCursor = Math.max(0, Math.min(activeAnswer.matches.length - 1, index));
      const scan = scanFor(activeMatch());
      if (scan && (scan.rt_min < windowRange[0] || scan.rt_min > windowRange[1])) windowRange = fullWindow;
      draw();
    }

    function hideXicReadout() {
      chart.querySelectorAll('[data-dm-crosshair], [data-dm-focus-dot]').forEach(element => { element.style.display = 'none'; });
      hideTooltip();
    }

    function showXicAt(svg, rt, focusPosIndex, apexes, pointer = null) {
      const d = svg.dataset, lo = +d.domainStart, hi = +d.domainEnd;
      const cx = +d.chartLeft + (rt - lo) / (hi - lo) * +d.chartWidth;
      const crosshair = svg.querySelector('[data-dm-crosshair]'), dot = svg.querySelector('[data-dm-focus-dot]');
      crosshair.setAttribute('x1', cx);
      crosshair.setAttribute('x2', cx);
      crosshair.style.display = '';
      dot.style.display = 'none';

      const rows = [], plain = [];
      item.curves.forEach(c => {
        if (!c.raw_rts.length) return;
        const scan = nearest(c.raw_rts, rt), scanRt = c.raw_rts[scan], intensity = c.raw_intensities[scan];
        const active = c.position_index === focusPosIndex;
        if (active) {
          const lowY = +d.signalLow, highY = +d.signalHigh;
          dot.setAttribute('stroke', color(c.position_index));
          dot.setAttribute('cx', cx);
          dot.setAttribute('cy', +d.chartTop + +d.chartHeight - (intensity - lowY) / (highY - lowY || 1) * +d.chartHeight);
          dot.style.display = '';
        }
        const row = node('span', undefined, active ? 'dm-tip-row is-active' : 'dm-tip-row');
        const id = node('span', undefined, 'dm-tip-id'), name = labelFor(c.position_label);
        id.append(swatch(c.position_index, 14), document.createTextNode(name));
        row.append(id, node('span', `${scanRt === rt ? '' : `RT ${number(scanRt)} · `}${rawIntensity(intensity)}`));
        rows.push(row);
        plain.push(`${name}: RT ${number(scanRt)} · ${rawIntensity(intensity)}`);
      });

      const marker = reading.chartRect(svg, cx, dot.style.display ? +d.chartTop : Number(dot.getAttribute('cy')), 5);
      showTooltip([node('strong', `RT ${number(rt)} min`), ...rows], pointer ? reading.joinRects(marker, reading.pointRect(pointer.clientX, pointer.clientY)) : marker,
        {keep:apexes.map(({x, y}) => reading.chartRect(svg, x, y, 6)).reduce(reading.joinRects), announce:plain.join('　'), byKey:!pointer});
    }

    function drawXic() {
      renderXic(chart, windowRange, width, xicPresentation);
      const padding = Math.round(Math.max(apex - fullWindow[0], fullWindow[1] - apex) * 10) / 10;
      range.textContent = windowRange === candidateWindow ? `前後 ${number(padding)} min` : '候選峰';
      const svg = chart.querySelector('svg');
      if (!svg) { range.hidden = true; return; }
      svg.setAttribute('tabindex', '0');
      svg.setAttribute('aria-label', '離子組原始 XIC；左右鍵查看 scan');
      const d = svg.dataset, lo = +d.domainStart, hi = +d.domainEnd;
      const x = value => +d.chartLeft + (value - lo) / (hi - lo) * +d.chartWidth;
      const top = +d.chartTop, bottom = +d.chartTop + +d.chartHeight;
      const lowY = +d.signalLow, highY = +d.signalHigh;
      const y = value => bottom - (value - lowY) / (highY - lowY || 1) * +d.chartHeight;

      const boundsLayer = mark('g', {'aria-hidden':'true', 'pointer-events':'none'});
      if (windowRange !== candidateWindow) {
        boundsLayer.append(mark('rect', {x:x(candidateWindow[0]), y:top, width:x(candidateWindow[1]) - x(candidateWindow[0]), height:bottom - top, fill:'var(--accent)', opacity:'0.1', 'data-dm-candidate-peak':true}));
      }
      saved.positions.forEach((p, idx) => {
        const bounds = p.peak_rt_window;
        if (!bounds || bounds[1] < lo || bounds[0] > hi) return;
        const g = mark('g', {'data-dm-bound':idx, style:'display:none'});
        const start = x(Math.max(lo, bounds[0])), end = x(Math.min(hi, bounds[1]));
        g.append(mark('rect', {x:start, y:top, width:Math.max(2, end - start), height:bottom - top, fill:color(idx), opacity:'0.08'}));
        bounds.filter(rt => rt >= lo && rt <= hi).forEach(rt => {
          g.append(mark('line', {x1:x(rt), x2:x(rt), y1:top, y2:bottom, stroke:color(idx), 'stroke-dasharray':'4 4', opacity:'0.55'}));
        });
        boundsLayer.append(g);
      });
      svg.insertBefore(boundsLayer, svg.querySelector('polyline'));

      const ticks = mark('g', {'aria-label':'MS2 時間點'});
      const scans = [...new Set((activeAnswer?.matches || []).map(scanFor))]
        .filter(scan => scan && scan.rt_min >= lo && scan.rt_min <= hi).sort((a, b) => a.rt_min - b.rt_min);
      scans.forEach((scan, index) => {
        const active = scan.scan_number === activeMatch().scan_number, tx = x(scan.rt_min);
        const tone = active ? 'var(--accent)' : 'var(--subtle)';
        const left = Math.max(tx - 7, index ? x((scans[index - 1].rt_min + scan.rt_min) / 2) : +d.chartLeft);
        const right = Math.min(tx + 7, index + 1 < scans.length ? x((scan.rt_min + scans[index + 1].rt_min) / 2) : +d.chartLeft + +d.chartWidth);
        ticks.append(
          mark('line', {x1:tx, x2:tx, y1:top, y2:active ? bottom : top + 12, stroke:tone, 'stroke-width':active ? 2 : 1.3, 'pointer-events':'none'}),
          mark('polygon', {points:`${tx - 3.5},${top} ${tx + 3.5},${top} ${tx},${top + 5.5}`, fill:tone, 'pointer-events':'none'}),
          mark('rect', {x:left, y:top, width:Math.max(0, right - left), height:24, fill:'transparent', 'data-ms2-scan':scan.scan_number}),
        );
      });
      svg.append(
        ticks,
        mark('line', {'data-dm-crosshair':true, y1:top, y2:bottom, stroke:'var(--subtle)', 'stroke-width':1, 'pointer-events':'none', style:'display:none'}),
        mark('circle', {'data-dm-focus-dot':true, r:3.8, fill:'var(--surface)', 'stroke-width':2.2, 'pointer-events':'none', style:'display:none'}),
      );

      const visibleCurves = item.curves.map(c => {
        const scans = c.raw_rts.map((rt, i) => ({rt, intensity: c.raw_intensities[i]})).filter(s => s.rt >= lo && s.rt <= hi);
        const line = [...svg.querySelectorAll('polyline')].find(p => p.dataset.positionLabel === c.position_label);
        return {position: c.position_index, label: c.position_label, scans, rts: scans.map(s => s.rt), points: Array.from(line?.points || [], ({x, y}) => ({x, y}))};
      }).filter(c => c.scans.length);
      const apexes = visibleCurves.map(c => c.scans.reduce((best, scan) => scan.intensity > best.intensity ? scan : best))
        .map(scan => ({x: x(scan.rt), y: y(scan.intensity)}));
      function probe(event) {
        const at = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
        if (at.x < +d.chartLeft || at.x > +d.chartLeft + +d.chartWidth || at.y < top || at.y > bottom) return null;
        const target = lo + (at.x - +d.chartLeft) / +d.chartWidth * (hi - lo);
        let found = visibleCurves.find(c => c.label === event.target.dataset.positionLabel), minGap = Infinity;
        if (!found) for (const curve of visibleCurves) {
          const gap = distanceToLine(curve.points, at);
          if (gap < minGap) { minGap = gap; found = curve; }
        }
        return found && {rt: found.rts[nearest(found.rts, target)], position: found.position};
      }

      svg.addEventListener('click', event => {
        const marker = event.target.closest('[data-ms2-scan]');
        if (marker) {
          const current = activeMatch(), scanNumber = Number(marker.dataset.ms2Scan);
          if (scanNumber === current.scan_number) return;
          const matches = activeAnswer.matches, onScan = matches.filter(m => m.scan_number === scanNumber);
          selectMatch(matches.indexOf(onScan.find(m => m.position_label === current.position_label) || onScan[0]));
          return;
        }
        const hit = probe(event);
        if (hit) togglePin(hit.position);
      });
      svg.addEventListener('pointermove', event => {
        const marker = event.target.closest('[data-ms2-scan]');
        if (marker) {
          const scan = scans.find(s => s.scan_number === Number(marker.dataset.ms2Scan));
          clearReadout();
          showTooltip([node('strong', `MS2 #${scan.scan_number}`), node('span', `RT ${number(scan.rt_min)} min`),
            ...activeAnswer.matches.filter(m => m.scan_number === scan.scan_number).map(m => node('span', `${labelFor(m.position_label)} · ${mz4(m.precursor_mz)} → ${mz4(m.product_mz)}`))], marker.getBoundingClientRect());
          return;
        }
        const hit = probe(event);
        hover(hit?.position ?? null);
        if (hit) showXicAt(svg, hit.rt, hit.position, apexes, event);
        else hideXicReadout();
      });
      svg.addEventListener('pointerleave', () => { hideXicReadout(); hover(null); });
      svg.addEventListener('blur', hideXicReadout);

      const scanRts = [...new Set(visibleCurves.flatMap(c => c.rts))].sort((a, b) => a - b);
      let cursor = 0;
      svg.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight'].includes(event.key) || !scanRts.length) return;
        event.preventDefault(); event.stopPropagation();
        cursor = Math.max(0, Math.min(scanRts.length - 1, cursor + (event.key === 'ArrowRight' ? 1 : -1)));
        showXicAt(svg, scanRts[cursor], hoverIndex ?? pinnedIndex, apexes);
      });
    }

    function draw() {
      hideTooltip();
      const available = Math.max(320, chart.clientWidth);
      if (available !== width) {
        width = available;
        drawPattern();
      }
      drawXic();
      drawSpectrum();
      applyFocus();
    }

    function drawSpectrum() {
      const match = activeMatch();
      ms2.hidden = !match;
      spectrum.replaceChildren();
      if (!match) return;
      const count = activeAnswer.matches.length, scan = scanFor(match);
      const kind = activeAnswer.kind;
      const value = match.observed_loss_da != null ? mz4(match.observed_loss_da) + " Da" : activeAnswer.unit === "m/z" ? "m/z " + mz4(match.product_mz) : mz4(activeAnswer.target) + " " + activeAnswer.unit;
      ms2Heading.textContent = labelFor(match.position_label) + " · " + kind + " " + value;
      const recorded = scan && mz4(scan.precursor_mz), precursor = mz4(match.precursor_mz);
      ms2Meta.textContent = [
        ...((scan?.activation || match.activation) ? [scan?.activation || match.activation] : []),
        `${precursor}（${precursorBasis(match.reference_source)}） → ${mz4(match.product_mz)}`,
        ...(recorded && recorded !== precursor ? [`scan 記錄前驅 ${recorded}`] : []),
        `#${match.scan_number}`, ...(scan ? [`${scan.rt_min.toFixed(2)} min`] : []),
      ].join(' · ');
      supportNav.hidden = count < 2;
      supportIndex.textContent = `${matchCursor + 1} / ${count}`;
      previous.disabled = matchCursor === 0;
      next.disabled = matchCursor === count - 1;
      if (!scan?.mz.length) {
        spectrum.append(node('p', `支持紀錄 #${match.scan_number} 缺少 spectrum。`, 'dm-limitation'));
        return;
      }

      const W = width, H = 215, L = 62, R = W - 26, T = 36, B = H - 38;
      let lo = Infinity, hi = -Infinity, max = 1;
      scan.mz.forEach((mz, i) => { lo = Math.min(lo, mz); hi = Math.max(hi, mz); max = Math.max(max, scan.intensity[i]); });
      if (lo === hi) { lo -= 1; hi += 1; }
      const x = value => L + (value - lo) / (hi - lo) * (R - L);
      const y = value => B - value / max * (B - T);

      const svg = mark('svg', {viewBox:`0 0 ${W} ${H}`, role:'img', tabindex:0, 'aria-label':`MS2 scan ${scan.scan_number}；左右鍵查看 fragment`, 'data-spectrum-scan':scan.scan_number});
      for (let i = 0; i <= 4; i++) {
        const mz = lo + (hi - lo) * i / 4, value = max * i / 4;
        svg.append(mark('line', {x1:L, x2:R, y1:y(value), y2:y(value), class:'plot-grid'}));
        const anchor = i === 0 ? 'start' : i === 4 ? 'end' : 'middle';
        svg.append(mark('text', {x:x(mz), y:B + 18, 'text-anchor':anchor, class:'plot-label'}, mz.toFixed(1)));
        svg.append(mark('text', {x:L - 8, y:y(value) + 4, 'text-anchor':'end', class:'plot-label'}, scientific(value, 1)));
      }
      svg.append(mark('path', {d:`M${L},${T}V${B}H${R}`, class:'plot-axis'}));
      svg.append(mark('text', {x:(L + R) / 2, y:H - 4, 'text-anchor':'middle', class:'plot-label'}, 'm/z'));

      scan.mz.forEach((mz, i) => {
        svg.append(mark('line', {x1:x(mz), x2:x(mz), y1:B, y2:y(scan.intensity[i]), stroke:'var(--subtle)', 'stroke-width':1.5, opacity:'0.75'}));
      });
      const highlight = mark('line', {stroke:'var(--ink)', 'stroke-width':3, 'pointer-events':'none', 'data-spectrum-highlight':true, style:'display:none'});
      svg.append(highlight);

      const productIndex = scan.mz.indexOf(match.product_mz);
      if (productIndex >= 0) {
        const px = x(match.product_mz), py = y(scan.intensity[productIndex]);
        svg.append(mark('line', {x1:px, x2:px, y1:B, y2:py, stroke:'var(--accent)', 'stroke-width':2.8, 'data-nl-product-mz':match.product_mz}));
        svg.append(mark('circle', {cx:px, cy:py, r:3.5, fill:'var(--accent)', 'pointer-events':'none'}));
        const anchor = px > R - 95 ? 'end' : px < L + 95 ? 'start' : 'middle';
        svg.append(mark('text', {x:px, y:16, 'text-anchor':anchor, 'font-weight':'var(--weight-emphasis)', fill:'var(--ink)', 'data-nl-product-label':true}, `${kind} 產物 ${mz4(match.product_mz)}`));
        svg.append(mark('path', {d:`M${px},22 L${px},${Math.max(24, py - 5)}`, fill:'none', stroke:'var(--accent)', 'stroke-dasharray':'2 2', 'pointer-events':'none', 'data-nl-leader':true}));
      } else {
        spectrum.append(node('p', '保存的產物不在此 spectrum。', 'dm-limitation'));
      }

      function showPeak(index, pointer = null) {
        const mz = scan.mz[index], intensity = scan.intensity[index];
        const px = x(mz), py = y(intensity);
        for (const [key, value] of Object.entries({x1:px, x2:px, y1:B, y2:py})) highlight.setAttribute(key, value);
        highlight.style.display = '';
        const peak = reading.chartRect(svg, px, py, 5);
        const isProd = mz === match.product_mz;
        const detail = `${rawIntensity(intensity)}${isProd ? ` · ${kind} 產物 (${number(match.product_base_ratio * 100)}%)` : ''}`;
        showTooltip([node('strong', `m/z ${mz4(mz)}`), node('span', detail)], pointer ? reading.joinRects(peak, reading.pointRect(pointer.clientX, pointer.clientY)) : peak,
          {announce:`m/z ${mz} · 原始強度 ${rawIntensity(intensity)}`, byKey:!pointer});
      }

      svg.addEventListener('pointermove', event => {
        const box = svg.getBoundingClientRect();
        const vx = (event.clientX - box.left) / box.width * W;
        if (vx < L || vx > R) { highlight.style.display = 'none'; hideTooltip(); return; }
        const target = lo + (vx - L) / (R - L) * (hi - lo);
        let index = 0;
        scan.mz.forEach((mz, i) => { if (Math.abs(mz - target) < Math.abs(scan.mz[index] - target)) index = i; });
        showPeak(index, event);
      });
      for (const leave of ['pointerleave', 'blur']) svg.addEventListener(leave, () => { highlight.style.display = 'none'; hideTooltip(); });

      let cursor = 0;
      svg.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault(); event.stopPropagation();
        cursor = Math.max(0, Math.min(scan.mz.length - 1, cursor + (event.key === 'ArrowRight' ? 1 : -1)));
        showPeak(cursor);
      });
      spectrum.append(svg);
    }

    draw();
    const observer = new ResizeObserver(() => { if (Math.max(320, chart.clientWidth) !== width) draw(); });
    observer.observe(chart);
    return {destroy() { observer.disconnect(); stopEscape(); root.remove(); }};
  }
  window.XicInspectorIonGroup = Object.freeze({mount});
})();
