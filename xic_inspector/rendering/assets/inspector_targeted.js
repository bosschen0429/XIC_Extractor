(() => {
  function renderTargetedCurves(payload, {root, setHTML, cleanups, reading}) {
    const node = (tag, text, cls) => {
      const el = document.createElement(tag);
      if (text !== undefined) el.textContent = text;
      if (cls) el.className = cls;
      return el;
    };
    const finite = value => typeof value === 'number' && Number.isFinite(value);
    const number = value => finite(value) ? Number(value.toPrecision(4)).toLocaleString('en-US') : '—';
    const area = value => finite(value) ? scientific(value) : String(value ?? '—');
    const review = node('main', undefined, 'tx-review');
    root.classList.add('tx-body');
    root.append(review);
    const heading = node('header', undefined, 'tx-heading');
    const sampleName = node('p', '', 'tx-sample-name sr-only');
    heading.append(sampleName);
    const itemSelect = node('select'); itemSelect.setAttribute('aria-label', '目標');
    for (const [index, item] of payload.items.entries()) {
      itemSelect.append(new Option(item.curves.find(c => !c.quality_flags.paired_istd)?.quality_flags.target_label || item.title, String(index)));
    }
    if (payload.items.length > 1) heading.append(itemSelect);
    const sampleSelect = node('select'); sampleSelect.setAttribute('aria-label', '樣本');
    heading.append(sampleSelect); review.append(heading);
    const toolbar = node('div', undefined, 'tx-toolbar');
    const legend = node('div', undefined, 'tx-legend');
    legend.append(node('span', '原始 scan 點', 'tx-raw-key'), node('span', '平滑線', 'tx-smooth-key'));
    const range = node('div', undefined, 'axis-switch');
    range.setAttribute('role', 'group'); range.setAttribute('aria-label', '顯示範圍');
    const nearby = node('button', '峰附近'), full = node('button', '完整 RT');
    nearby.type = full.type = 'button';
    range.append(nearby, full);
    toolbar.append(legend, range);
    review.append(toolbar);
    const charts = node('div', undefined, 'tx-charts');
    const tip = node('div', undefined, 'curve-tooltip'); tip.setAttribute('role', 'tooltip'); tip.hidden = true;
    review.append(charts, tip);
    let item, sample, rtWindow, plotted = [], shown = null;
    function hideReading() {
      shown = null; tip.hidden = true;
      for (const {cursor} of plotted) cursor.style.display = 'none';
    }
    function showReading(plot, index, pointer = null) {
      const [rt, intensity] = plot.points[index], at = plot.x(rt), marker = reading.chartRect(plot.svg, at, plot.y(intensity), 5);
      shown = {plot, index, keyed: !pointer};
      for (const each of plotted) {
        const [line, dot] = each.cursor.children;
        line.setAttribute('x1', at); line.setAttribute('x2', at);
        dot.style.display = each === plot ? '' : 'none';
        each.cursor.style.display = '';
      }
      const dot = plot.cursor.lastElementChild;
      dot.setAttribute('cx', at); dot.setAttribute('cy', plot.y(intensity));
      tip.replaceChildren(node('strong', `RT ${rt.toFixed(4)} min`), node('span', `原始 scan ${scientific(intensity)}`));
      tip.hidden = false;
      reading.placeTooltip(tip, review, pointer ? reading.joinRects(marker, reading.pointRect(pointer.clientX, pointer.clientY)) : marker,
        reading.chartRect(plot.svg, plot.x(plot.points[plot.apex][0]), plot.y(plot.points[plot.apex][1]), 8));
    }
    function bindReading(plot) {
      plot.svg.addEventListener('pointermove', event => {
        const at = new DOMPoint(event.clientX, event.clientY).matrixTransform(plot.svg.getScreenCTM().inverse());
        if (at.x < plot.left || at.x > plot.right) return hideReading();
        const away = index => Math.abs(plot.x(plot.points[index][0]) - at.x);
        showReading(plot, plot.points.reduce((best, _, index) => away(index) < away(best) ? index : best, 0), event);
      });
      plot.svg.addEventListener('pointerleave', hideReading);
      plot.svg.addEventListener('pointerdown', event => {
        if (event.button) return;
        const brush = plot.svg.querySelector('.tx-brush');
        const along = move => Math.max(plot.left, Math.min(plot.right,
          new DOMPoint(move.clientX, move.clientY).matrixTransform(plot.svg.getScreenCTM().inverse()).x));
        const from = along(event);
        let to = from;
        const drag = move => {
          hideReading();
          to = along(move);
          brush.setAttribute('x', Math.min(from, to)); brush.setAttribute('width', Math.abs(to - from));
        };
        plot.svg.setPointerCapture(event.pointerId);
        plot.svg.addEventListener('pointermove', drag);
        plot.svg.addEventListener('lostpointercapture', () => {
          plot.svg.removeEventListener('pointermove', drag);
          brush.setAttribute('width', 0);
          if (Math.abs(to - from) > 8) setWindow([Math.min(from, to), Math.max(from, to)].map(plot.timeAt));
        }, {once: true});
      });
      plot.svg.addEventListener('blur', hideReading);
      plot.svg.addEventListener('keydown', event => {
        const scale = {'+': 0.5, '=': 0.5, '-': 2}[event.key];
        if (scale && !event.ctrlKey && !event.metaKey && (scale > 1 || plot.points.length > 2)) {
          event.preventDefault();
          const [first, last] = extent(), half = (rtWindow[1] - rtWindow[0]) * scale / 2;
          const at = plot.points[shown?.plot === plot ? shown.index : plot.apex][0];
          setWindow([Math.max(first, at - half), Math.min(last, at + half)]);
          plotted.find(each => each.label === plot.label).svg.focus();
          return;
        }
        const step = {ArrowLeft: -1, ArrowRight: 1}[event.key];
        if (!step) return;
        event.preventDefault(); event.stopPropagation();
        showReading(plot, shown?.plot === plot ? Math.max(0, Math.min(plot.points.length - 1, shown.index + step)) : plot.apex);
      });
    }
    cleanups.push(reading.listenEscape(root, () => {
      if (!shown?.keyed) return false;
      hideReading(); return true;
    }));
    const traces = () => item.curves.filter(curve => curve.sample_id === sample);
    const extent = () => {
      const current = traces().filter(c => c.raw_rts.length > 0);
      if (!current.length) return null;
      return [Math.min(...current.map(c => c.raw_rts[0])), Math.max(...current.map(c => c.raw_rts[c.raw_rts.length - 1]))];
    };
    function setWindow(value, chosen = null) {
      rtWindow = value && value[0] < value[1] ? value : null;
      for (const button of range.children) button.setAttribute('aria-pressed', String(button === chosen));
      draw();
    }
    const showNearby = () => setWindow(item.review_rt_window || extent(), nearby);
    function draw() {
      hideReading(); plotted = [];
      charts.replaceChildren();
      if (!rtWindow) return;
      const width = Math.max(300, root.clientWidth - 34), height = 210;
      const [lo, hi] = rtWindow, left = 58, right = width - 14, top = 24, bottom = height - 30;
      const x = value => left + (value - lo) / (hi - lo) * (right - left);
      for (const curve of traces()) {
        const flags = curve.quality_flags, paired = flags.paired_istd;
        const card = node('section', undefined, `tx-chart${paired ? ' tx-istd' : ''}`);
        const head = node('div', undefined, 'tx-chart-heading');
        const identity = node('div');
        identity.append(node('span', paired ? '配對 ISTD' : flags.target_role === 'ISTD' ? 'ISTD' : '目標', 'tx-role'), node('h2', flags.target_label, 'tx-chart-title'));
        identity.title = `m/z ${curve.provenance.mz.toFixed(4)}`;
        const metadata = node('p', `面積 ${area(flags.saved_area)}`, 'tx-chart-meta');
        head.append(identity, metadata); card.append(head);
        const failures = flags.reference_support_failures || [];
        const supportReason = failures.includes('insufficient_original_xic_support')
          ? '原始訊號支撐不足：近 ISTD 段少於 2 個高於基線的原始 scan。'
          : failures.includes('insufficient_original_xic_continuity')
          ? '原始訊號支撐不足：近 ISTD 段沒有連續的有效原始 scan。' : '';
        if (supportReason) {
          card.append(node('p', `ND 訊號檢查 · ${supportReason}`, 'tx-support-note'));
        }
        const series = curve.processed_curves.find(s => s.kind === 'smoothed');
        const points = series?.rts.flatMap((rt, i) => rt >= lo && rt <= hi && finite(series.intensities[i]) ? [[rt, series.intensities[i]]] : []) || [];
        const rawPoints = curve.raw_rts.flatMap((rt, i) => rt >= lo && rt <= hi && finite(curve.raw_intensities[i]) ? [[rt, curve.raw_intensities[i]]] : []);
        if (!points.length) {
          card.append(node('p', '此 RT 範圍沒有訊號點。', 'tx-empty')); charts.append(card); continue;
        }
        let low = 0, high = 0;
        [...points, ...rawPoints].forEach(([, value]) => { low = Math.min(low, value); high = Math.max(high, value); });
        if (low === high) high = low + 1;
        const y = value => bottom - (value - low) / (high - low) * (bottom - top);
        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('viewBox', `0 0 ${width} ${height}`); svg.setAttribute('role', 'img');
        svg.setAttribute('aria-label', `${flags.target_label} XIC，RT ${number(lo)} 到 ${number(hi)} 分鐘${rawPoints.length ? '；左右鍵讀取原始 scan，加減鍵縮放' : ''}`);
        let markup = '';
        for (let i = 0; i <= 3; i++) {
          const value = low + (high - low) * i / 3, yp = y(value);
          markup += `<line class="tx-grid" x1="${left}" x2="${right}" y1="${yp}" y2="${yp}"/><text x="${left - 9}" y="${yp + 4}" text-anchor="end">${scientific(value, 1)}</text>`;
        }
        for (let i = 0; i <= 4; i++) {
          const value = lo + (hi - lo) * i / 4;
          markup += `<text x="${x(value)}" y="${height - 8}" text-anchor="middle">${value.toFixed(2)}</text>`;
        }
        if (finite(curve.bound_left_rt) && finite(curve.bound_right_rt)) {
          const a = Math.max(lo, curve.bound_left_rt), b = Math.min(hi, curve.bound_right_rt);
          if (b > a) markup += `<rect class="tx-saved-bounds" x="${x(a)}" y="${top}" width="${x(b) - x(a)}" height="${bottom - top}"/>`;
          if (finite(curve.apex_rt) && curve.apex_rt >= lo && curve.apex_rt <= hi) markup += `<line class="tx-apex" x1="${x(curve.apex_rt)}" x2="${x(curve.apex_rt)}" y1="${top}" y2="${bottom}"/><text class="tx-apex-label" x="${x(curve.apex_rt)}" y="${top - 7}">${curve.apex_rt.toFixed(2)}</text>`;
        }
        markup += `<polyline data-kind="smoothed" points="${points.map(([rt, intensity]) => `${x(rt)},${y(intensity)}`).join(' ')}"/>`;
        markup += rawPoints.map(([rt, intensity]) => `<circle data-kind="raw" cx="${x(rt)}" cy="${y(intensity)}" r="2.2"/>`).join('');
        markup += `<rect class="tx-brush" y="${top}" height="${bottom - top}" width="0"/><g class="chart-cursor" style="display:none"><line y1="${top}" y2="${bottom}"/><circle r="4"/></g>`;
        setHTML(svg, markup); card.append(svg); charts.append(card);
        if (!rawPoints.length) continue;
        svg.tabIndex = 0;
        const plot = {label: flags.target_label, svg, x, y, left, right, timeAt: at => lo + (at - left) / (right - left) * (hi - lo), points: rawPoints, cursor: svg.lastElementChild, apex: rawPoints.reduce((best, [, value], index) => value > rawPoints[best][1] ? index : best, 0)};
        plotted.push(plot); bindReading(plot);
      }
    }
    function selectSample() {
      sample = sampleSelect.value; sampleName.textContent = sample;
      showNearby();
    }
    function selectItem() {
      item = payload.items[Number(itemSelect.value) || 0];
      const ids = [...new Set(item.curves.map(c => c.sample_id))];
      sampleSelect.replaceChildren(...ids.map(id => new Option(id, id)));
      sampleSelect.hidden = ids.length === 1;
      selectSample();
    }
    nearby.addEventListener('click', showNearby);
    full.addEventListener('click', () => setWindow(extent(), full));
    sampleSelect.addEventListener('change', selectSample); itemSelect.addEventListener('change', selectItem);
    selectItem();
    let previousWidth = review.clientWidth;
    const observer = new ResizeObserver(() => { if (review.clientWidth !== previousWidth) { previousWidth = review.clientWidth; draw(); } });
    observer.observe(review);
    cleanups.push(() => observer.disconnect());
  }

  function renderTargetedWorkbook(payload, {root, onRequestCurves, attentionOnly, onFocusChange}) {
    const groupOf = new Map((payload.samples || []).map(sample => [sample.id, sample]));
    const element = (tag, text, className) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      if (className) node.className = className;
      return node;
    };
    const value = (v, digits = 4) => v === null || v === undefined || v === ''
      ? '未提供' : typeof v === 'number' ? v.toLocaleString('en-US', {maximumFractionDigits: digits}) : String(v);
    const range = (start, end) => `${value(start)} – ${value(end)} min`;
    const rtSetting = (start, end) => start === end && start !== null && start !== undefined && start !== ''
      ? `預期 RT ${value(start)} min` : `設定 RT ${range(start, end)}`;
    const counted = v => v === true || v === 'TRUE' ? '已計入' : v === false || v === 'FALSE' ? '未計入' : '未記錄';
    const labelNote = record => [record['依據'] && `依據：${record['依據']}`, record['疑點'] && `疑點：${record['疑點']}`]
      .filter(Boolean).join('　');
    const timeAxis = positions => {
      if (!positions.length) return {lo: 0, hi: 1, ticks: [], digits: 0};
      const first = Math.min(...positions), last = Math.max(...positions);
      const margin = Math.max((last - first) * 0.06, 0.1);
      const lo = first - margin, hi = last + margin;
      const step = [0.1, 0.2, 0.5, 1, 2, 5, 10].find(size => (hi - lo) / size <= 6) || 20;
      const ticks = [];
      for (let at = Math.ceil(lo / step) * step; at < hi; at += step) ticks.push(at);
      return {lo, hi, ticks, digits: step < 1 ? 1 : 0};
    };
    const isNumber = v => typeof v === 'number' && Number.isFinite(v);
    const saved = v => v === null || v === undefined || v === '' ? '—' : value(v);
    const savedArea = v => isNumber(v) ? scientific(v) : saved(v);
    const facts = pairs => {
      const grid = element('dl', undefined, 'tgt-facts');
      for (const [label, saved] of pairs) {
        const field = element('div');
        field.append(element('dt', label), element('dd', value(saved)));
        grid.append(field);
      }
      return grid;
    };
    const review = element('main', undefined, 'tgt-review');
    for (const item of payload.items) {
      const target = item.details.target, focus = item.details.focus;
      const istdRecords = item.details.istd_records || {};
      const focusSet = new Set(focus.samples);
      const section = element('section');
      if (payload.items.length > 1) section.append(element('h2', item.title));
      const records = item.details.records;
      const filters = [
        ['all', '全部', () => true],
        ['focus', '需先看', record => focusSet.has(record.SampleName)],
      ].map(([key, label, keep]) => ({key, label, keep, count: records.filter(keep).length}));
      const bar = element('div', undefined, 'tgt-filter');
      bar.setAttribute('role', 'group');
      bar.setAttribute('aria-label', '篩選樣本');
      const table = element('table', undefined, 'tgt-table');
      const isIstd = String(target.Role).toLowerCase() === 'istd';
      const paired = Object.keys(istdRecords).length > 0;
      const canLoadCurves = Boolean(onRequestCurves);
      const expected = isNumber(target['RT min']) && isNumber(target['RT max']) ? [target['RT min'], target['RT max']] : [];
      const positions = [...records.flatMap(record => [record.RT, record.PeakStart, record.PeakEnd]),
        ...Object.values(istdRecords).map(record => record.RT), ...expected].filter(isNumber);
      const axis = timeAxis(positions);
      const place = rt => `${(rt - axis.lo) / (axis.hi - axis.lo) * 100}%`;
      const mark = (className, rt) => {
        const node = element('i', undefined, className);
        node.style.left = place(rt);
        return node;
      };
      const isCounted = record => counted(record['Counted Detection']) === '已計入';
      const areaMark = (record, largest, className) => {
        const area = record?.Area;
        if (isNumber(area) && !isCounted(record)) return element('span', counted(record['Counted Detection']), 'tgt-uncounted');
        const bar = element('span', undefined, `tgt-bar${className}`);
        if (isNumber(area) && area > 0) {
          const fill = element('i');
          fill.style.width = `${area / largest * 100}%`;
          bar.append(fill);
        }
        return bar;
      };
      const largestCounted = list => Math.max(0, ...list.filter(isCounted).map(record => record.Area).filter(isNumber));
      const topArea = largestCounted(records);
      const topIstdArea = largestCounted(Object.values(istdRecords));

      const legend = element('p', undefined, 'tgt-legend');
      const key = (className, text) => {
        const entry = element('span');
        entry.append(element('i', undefined, className), document.createTextNode(text));
        legend.append(entry);
      };
      const own = isIstd ? ' istd' : '';
      key(`tgt-apex counted${own}`, '計入');
      key(`tgt-apex missed${own}`, '未計入');
      if (paired) key('tgt-istd-apex', target['ISTD Pair']);
      if (expected.length) key('tgt-expected', rtSetting(...expected));

      const head = element('tr');
      const sampleHead = element('th', '樣本'), readout = element('span', undefined, 'tgt-reading');
      sampleHead.append(readout);
      const groups = new Map([...groupOf.values()].filter(sample => 'group' in sample).map(sample => [sample.group || 'Other', sample.group_color]));
      if (groups.size > 1) for (const [name, color] of groups) {
        const entry = element('span', undefined, 'tgt-group'), dot = element('span', undefined, 'sample-dot');
        dot.style.background = color;
        entry.append(dot, document.createTextNode(name));
        sampleHead.append(entry);
      }
      const rtHead = element('th', undefined, 'tgt-rt'), ticks = element('div', undefined, 'tgt-axis');
      rtHead.append(element('span', 'RT (min)', 'sr-only'), ticks);
      for (const tick of axis.ticks) {
        const label = element('span', tick.toFixed(axis.digits));
        label.style.left = place(tick);
        ticks.append(label);
      }
      head.append(sampleHead, rtHead, element('th', '面積', 'tgt-area'));
      if (paired) head.append(element('th', 'ISTD 面積', 'tgt-istd'));
      head.append(element('th', '疑點'));
      const thead = element('thead');thead.append(head);
      const body = element('tbody');
      const rows = records.map(record => {
        const row = element('tr'), outcome = counted(record['Counted Detection']);
        const istd = istdRecords[record.SampleName], grouped = groupOf.get(record.SampleName);
        const sampleCell = element('td');
        if (grouped?.group_color) {
          const dot = element('span', undefined, 'sample-dot');
          dot.style.background = grouped.group_color;
          dot.title = grouped.group || 'Other';
          sampleCell.append(dot);
        }
        const view = element(canLoadCurves ? 'button' : 'span', record.SampleName, 'tgt-sample');
        sampleCell.append(view, element('span', outcome, 'sr-only'));

        const focused = focusSet.has(record.SampleName), unusual = focused && focus.kind !== 'mixed';
        row.classList.toggle('focus', focused);
        const labels = [
          ...(unusual ? ['與多數不同'] : []),
          ...(istd && counted(istd['Counted Detection']) !== '已計入' ? [`ISTD ${counted(istd['Counted Detection'])}`] : []),
          ...(outcome === '未記錄' ? [outcome] : []),
          ...item.details.attention_labels[record.SampleName],
        ];
        const extraLabels = labels.slice(2);

        const rtCell = element('td', undefined, 'tgt-rt'), strip = element('div', undefined, 'tgt-strip');
        for (const tick of axis.ticks) strip.append(mark('tgt-tick', tick));
        if (expected.length) strip.append(mark('tgt-expected', (expected[0] + expected[1]) / 2));
        if (istd && isNumber(istd.RT)) strip.append(mark('tgt-istd-apex', istd.RT));
        const reading = [];
        if (isNumber(record.RT)) {
          if (isNumber(record.PeakStart) && isNumber(record.PeakEnd)) {
            const span = mark(`tgt-span${own}`, record.PeakStart);
            span.style.width = `${(record.PeakEnd - record.PeakStart) / (axis.hi - axis.lo) * 100}%`;
            strip.append(span);
            reading.push(`積分 ${record.PeakStart.toFixed(2)}–${record.PeakEnd.toFixed(2)}`);
          }
          strip.append(mark(`tgt-apex ${outcome === '已計入' ? 'counted' : 'missed'}${own}`, record.RT));
          reading.unshift(`${record.RT.toFixed(4)} min`);
          if (istd && isNumber(istd.RT)) {
            const seconds = (record.RT - istd.RT) * 60;
            reading.push(`距 ISTD ${seconds < 0 ? '−' : '+'}${Math.abs(seconds).toFixed(1)} 秒`);
          }
        }
        if (record['依據']) reading.push(`依據 ${record['依據']}`);
        if (extraLabels.length) reading.push(`+${extraLabels.length}：${extraLabels.join('、')}`);
        rtCell.append(strip);

        const areaCell = element('td', undefined, 'tgt-area');
        areaCell.append(areaMark(record, topArea, own), element('span', savedArea(record.Area), isCounted(record) ? 'tgt-value' : 'tgt-value tgt-none'));
        row.append(sampleCell, rtCell, areaCell);
        if (paired) {
          const istdCell = element('td', undefined, 'tgt-istd');
          istdCell.title = `ISTD 面積 ${savedArea(istd?.Area)}`;
          istdCell.append(areaMark(istd, topIstdArea, ' istd'), element('span', savedArea(istd?.Area), 'sr-only'));
          row.append(istdCell);
        }
        const doubts = element('td', undefined, 'tgt-doubts');
        labels.slice(0, 2).forEach((label, index) => {
          const badge = element('span', label, unusual && !index ? 'tgt-badge attention' : 'tgt-badge');
          badge.title = label;
          doubts.append(badge);
        });
        if (extraLabels.length) doubts.append(element('span', `+${extraLabels.length}`, 'tgt-badge'));
        row.append(doubts);
        if (canLoadCurves) {
          view.type = 'button';view.setAttribute('aria-label', `看 ${record.SampleName} 的 ${item.title} XIC`);
          row.addEventListener('click', event => {
            if (!view.contains(event.target) && String(window.getSelection())) return;
            const shown = rows.filter(entry => !entry.row.hidden).map(entry => entry.record.SampleName);
            onRequestCurves({item_id: item.id, sample_id: record.SampleName, opener: view, sample_ids: shown,
              notes: Object.fromEntries(records.map(entry => [entry.SampleName, labelNote(entry)]))});
          });
        }
        body.append(row);
        return {record, row, reading: reading.join(' · ')};
      });
      const read = row => { readout.textContent = rows.find(entry => entry.row === row)?.reading || ''; };
      for (const type of ['pointerover', 'focusin']) body.addEventListener(type, event => read(event.target.closest('tr')));
      for (const type of ['pointerleave', 'focusout']) body.addEventListener(type, () => read(body.querySelector('tr:focus-within')));
      const applyFilter = active => {
        for (const {record, row} of rows) row.hidden = !active.keep(record);
        for (const button of bar.children) button.setAttribute('aria-pressed', String(button.dataset.filter === active.key));
      };
      for (const filter of filters) {
        if (filter.key !== 'all' && !filter.count) continue;
        const button = element('button', `${filter.label}（${filter.count}）`);
        button.type = 'button';button.dataset.filter = filter.key;
        button.addEventListener('click', () => { applyFilter(filter); onFocusChange?.(filter.key === 'focus'); });
        bar.append(button);
      }
      const top = element('div', undefined, 'tgt-top');
      if (bar.children.length > 1) top.append(bar);
      top.append(legend);
      section.append(top);
      applyFilter(attentionOnly && filters[1].count ? filters[1] : filters[0]);
      table.append(thead, body);
      const scroll = element('div', undefined, 'tgt-rows');scroll.append(table);
      section.append(scroll);
      const method = element('details', undefined, 'tgt-method');
      method.append(element('summary', '方法設定'));
      const provided = v => v !== null && v !== undefined && v !== '';
      method.append(facts([
        ['m/z 容差 (ppm)', target['ppm tol']],
        ['NL (Da)', target['NL (Da)']],
        ['NL 容差 warn / max (ppm)', provided(target['NL ppm warn']) || provided(target['NL ppm max'])
          ? `${value(target['NL ppm warn'])} / ${value(target['NL ppm max'])}` : null],
        ['樣本適用範圍', target['Sample applicability']],
        ['特異性', target['Specificity']],
      ].filter(([label, saved]) => label === 'NL (Da)' || provided(saved))));
      const ions = item.details.delta_mass_ions || [];
      if (ions.length) {
        const definitions = element('details'); definitions.append(element('summary', 'Delta Mass 伴隨離子'));
        definitions.append(facts([['基準離子', '目標 m/z（定量）'], ...ions.map(ion => [ion['Position'], `Δm/z ${Number(ion['Delta m/z']) > 0 ? '+' : ''}${ion['Delta m/z']} · 強度比範圍 ${ion['Ratio Min']}–${ion['Ratio Max']}（只記錄，不淘汰）${ion['Compare Shape'] === 'TRUE' ? ' · 比對峰形' : ''}`])]));
        definitions.append(facts([['m/z 容差 (ppm)', ions[0]['m/z Tolerance ppm']], ['共洗脫容差下限 (s)', ions[0]['Apex Floor sec']], ['最低峰形 r', ions[0]['Min Shape r']]]));
        method.append(definitions);
      }
      const methodEvidence = item.details.method_evidence || [];
      if (methodEvidence.length || (item.details.delta_mass_evidence || []).length) {
        const combinationLabel = methodEvidence.some(record => record['Combine'] === 'any') ? '任一符合' : '全部符合';
        const statuses = {matched: '符合', not_matched: '不符合', not_acquired: '沒有 MS2', not_evaluated: '未評估', TRUE: '是', FALSE: '否', pass: '通過', fail: '未通過'};
        for (const [title, records, fields, collapsed] of [
          [`特異性條件結果 · ${combinationLabel}`, item.details.method_evidence || [], [['SampleName', '樣本'], ['Candidate', '候選'], ['Candidate RT', '候選峰 RT'], ['Selected', '已選'], ['Method Accepted', '方法符合'], ['Condition', '條件編號'], ['Condition Label', '條件'], ['Status', '結果'], ['Reason', '說明']], false],
          ['Delta Mass 配對明細', item.details.delta_mass_evidence || [], [['SampleName', '樣本'], ['Candidate RT', '候選峰 RT'], ['Condition', '條件'], ['Pattern Status', '配對'], ['Position', '位置'], ['Expected m/z', '查詢 m/z'], ['Height Ratio to Quant', '相對基準離子強度'], ['Ratio Status', '比例參考'], ['Shape r', '峰形 r'], ['Reason', '原因']], true],
        ]) {
          if (!records.length) continue;
          const evidence = element(collapsed ? 'details' : 'div'); evidence.append(element(collapsed ? 'summary' : 'h4', title));
          const table = element('table', undefined, 'tgt-method-table'); const header = element('tr');
          for (const [, label] of fields) header.append(element('th', label));
          table.append(header);
          for (const record of records) {
            const row = element('tr');
            for (const [key] of fields) row.append(element('td', statuses[record[key]] || value(record[key])));
            table.append(row);
          }
          const scroll = element('div', undefined, 'tgt-table-scroll'); scroll.append(table); evidence.append(scroll); section.append(evidence);
        }
      }
      section.append(method);
      review.append(section);
    }
    if (!payload.items.length) review.append(element('p', '沒有符合條件的目標。'));
    root.append(review);
  }

  window.XicInspectorTargeted = Object.freeze({renderTargetedCurves, renderTargetedWorkbook});
})();
