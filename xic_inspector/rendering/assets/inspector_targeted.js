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
    const boundsLabel = node('label', undefined, 'tx-bounds');
    const bounds = node('input'); bounds.type = 'checkbox'; bounds.checked = true;
    boundsLabel.append(bounds, document.createTextNode('已保存峰界'));
    toolbar.append(legend, boundsLabel, node('span', '同一 RT 範圍 · 強度各自縮放', 'tx-scale-note'));
    const range = node('form', undefined, 'tx-range');
    const start = node('input'), end = node('input');
    for (const [field, label] of [[start, '顯示 RT 起點'], [end, '顯示 RT 終點']]) {
      field.type = 'number'; field.step = 'any'; field.required = true; field.setAttribute('aria-label', label);
      field.addEventListener('input', () => start.setCustomValidity(''));
    }
    const apply = node('button', '套用範圍'); apply.type = 'submit';
    const nearby = node('button', '峰附近'), full = node('button', '完整 RT');
    nearby.type = full.type = 'button';
    range.append(node('span', 'RT'), start, node('span', '–'), end, node('span', 'min'), apply, nearby, full);
    review.append(toolbar, range);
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
      plot.svg.addEventListener('blur', hideReading);
      plot.svg.addEventListener('keydown', event => {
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
    function setWindow(value) {
      if (!value || !finite(value[0]) || !finite(value[1]) || value[0] >= value[1]) {
        rtWindow = null;
        start.value = '';
        end.value = '';
        start.setCustomValidity('');
        draw();
        return;
      }
      rtWindow = value;
      start.value = String(Number(value[0].toFixed(4)));
      end.value = String(Number(value[1].toFixed(4)));
      start.setCustomValidity('');
      draw();
    }
    function draw() {
      hideReading(); plotted = [];
      charts.replaceChildren();
      if (!rtWindow) return;
      const width = Math.max(300, root.clientWidth - 34), height = 200;
      const [lo, hi] = rtWindow, left = 58, right = width - 14, top = 14, bottom = height - 30;
      const x = value => left + (value - lo) / (hi - lo) * (right - left);
      for (const curve of traces()) {
        const flags = curve.quality_flags, paired = flags.paired_istd;
        const card = node('section', undefined, `tx-chart${paired ? ' tx-istd' : ''}`);
        const head = node('div', undefined, 'tx-chart-heading');
        const identity = node('div');
        identity.append(node('span', paired ? '配對 ISTD' : flags.target_role === 'ISTD' ? 'ISTD' : '目標', 'tx-role'), node('h2', flags.target_label, 'tx-chart-title'));
        const integrated = finite(curve.bound_left_rt) && finite(curve.bound_right_rt) ? ` · 積分 ${curve.bound_left_rt.toFixed(4)}–${curve.bound_right_rt.toFixed(4)} min` : '';
        const metadata = node('p', `m/z ${curve.provenance.mz.toFixed(4)} · 保存 RT ${finite(curve.apex_rt) ? curve.apex_rt.toFixed(4) + ' min' : '—'}${integrated} · 面積 ${area(flags.saved_area)}`, 'tx-chart-meta');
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
        svg.setAttribute('aria-label', `${flags.target_label} XIC，RT ${number(lo)} 到 ${number(hi)} 分鐘${rawPoints.length ? '；左右鍵讀取原始 scan' : ''}`);
        let markup = '';
        for (let i = 0; i <= 3; i++) {
          const value = low + (high - low) * i / 3, yp = y(value);
          markup += `<line class="tx-grid" x1="${left}" x2="${right}" y1="${yp}" y2="${yp}"/><text x="${left - 9}" y="${yp + 4}" text-anchor="end">${scientific(value, 1)}</text>`;
        }
        for (let i = 0; i <= 4; i++) {
          const value = lo + (hi - lo) * i / 4;
          markup += `<text x="${x(value)}" y="${height - 8}" text-anchor="middle">${value.toFixed(2)}</text>`;
        }
        if (bounds.checked && finite(curve.bound_left_rt) && finite(curve.bound_right_rt)) {
          const a = Math.max(lo, curve.bound_left_rt), b = Math.min(hi, curve.bound_right_rt);
          if (b > a) markup += `<rect class="tx-saved-bounds" x="${x(a)}" y="${top}" width="${x(b) - x(a)}" height="${bottom - top}"/>`;
          if (finite(curve.apex_rt) && curve.apex_rt >= lo && curve.apex_rt <= hi) markup += `<line class="tx-apex" x1="${x(curve.apex_rt)}" x2="${x(curve.apex_rt)}" y1="${top}" y2="${bottom}"/>`;
        }
        markup += `<polyline data-kind="smoothed" points="${points.map(([rt, intensity]) => `${x(rt)},${y(intensity)}`).join(' ')}"/>`;
        markup += rawPoints.map(([rt, intensity]) => `<circle data-kind="raw" cx="${x(rt)}" cy="${y(intensity)}" r="2.2"/>`).join('');
        markup += `<g class="chart-cursor" style="display:none"><line y1="${top}" y2="${bottom}"/><circle r="4"/></g>`;
        setHTML(svg, markup); card.append(svg); charts.append(card);
        if (!rawPoints.length) continue;
        svg.tabIndex = 0;
        const plot = {svg, x, y, left, right, points: rawPoints, cursor: svg.lastElementChild, apex: rawPoints.reduce((best, [, value], index) => value > rawPoints[best][1] ? index : best, 0)};
        plotted.push(plot); bindReading(plot);
      }
    }
    function selectSample() {
      sample = sampleSelect.value; sampleName.textContent = sample;
      setWindow(item.review_rt_window || extent());
    }
    function selectItem() {
      item = payload.items[Number(itemSelect.value) || 0];
      const ids = [...new Set(item.curves.map(c => c.sample_id))];
      sampleSelect.replaceChildren(...ids.map(id => new Option(id, id)));
      sampleSelect.hidden = ids.length === 1;
      selectSample();
    }
    range.addEventListener('submit', event => {
      event.preventDefault();
      const lo = start.valueAsNumber, hi = end.valueAsNumber;
      if (!finite(lo) || !finite(hi) || lo >= hi) {
        start.setCustomValidity('起點必須小於終點。'); start.reportValidity(); return;
      }
      setWindow([lo, hi]);
    });
    nearby.addEventListener('click', () => setWindow(item.review_rt_window || extent()));
    full.addEventListener('click', () => setWindow(extent()));
    bounds.addEventListener('change', draw);
    sampleSelect.addEventListener('change', selectSample); itemSelect.addEventListener('change', selectItem);
    selectItem();
    let previousWidth = review.clientWidth;
    const observer = new ResizeObserver(() => { if (review.clientWidth !== previousWidth) { previousWidth = review.clientWidth; draw(); } });
    observer.observe(review);
    cleanups.push(() => observer.disconnect());
  }

  function renderTargetedWorkbook(payload, {root, onRequestCurves, badges, attentionOnly, onFocusChange}) {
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
    const labelCell = text => {
      const cell = element('td', text, 'tgt-reason');
      cell.title = text;
      return cell;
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
      const context = [target.Role, target['ISTD Pair'] ? `配對 ISTD：${target['ISTD Pair']}` : null, rtSetting(target['RT min'], target['RT max'])].filter(Boolean);
      section.append(element('p', context.join(' · '), 'tgt-context'));
      const records = item.details.records;
      const filters = [
        ['all', '全部', () => true],
        ['focus', '需先看', record => focusSet.has(record.SampleName)],
      ].map(([key, label, keep]) => ({key, label, keep, count: records.filter(keep).length}));
      const bar = element('div', undefined, 'tgt-filter');
      bar.setAttribute('role', 'group');
      bar.setAttribute('aria-label', '篩選樣本');
      const table = element('table', undefined, 'tgt-table');
      const head = element('tr');
      const paired = Object.keys(istdRecords).length > 0;
      const canLoadCurves = Boolean(onRequestCurves);
      const titles = ['樣本', 'RT (min)', '面積', '結果', ...(paired ? ['ISTD 面積'] : []), '依據', '疑點', ...(canLoadCurves ? ['操作'] : [])];
      const numeric = ['RT (min)', '面積', 'ISTD 面積'];
      for (const title of titles) {
        const cell = element('th', title === '操作' ? undefined : title, title === '操作' ? 'tgt-action' : numeric.includes(title) ? 'tgt-number' : '');
        if (title === '操作') cell.append(element('span', title, 'sr-only'));
        head.append(cell);
      }
      const thead = element('thead');thead.append(head);
      const body = element('tbody');
      const rows = records.map(record => {
        const row = element('tr');
        const sampleCell = element('td'), name = element('span', record.SampleName, 'tgt-sample');
        const grouped = groupOf.get(record.SampleName);
        if (grouped?.group_color) {
          const dot = element('span', undefined, 'sample-dot');
          dot.style.background = grouped.group_color;
          sampleCell.append(dot);
        }
        sampleCell.append(name);
        if (grouped && 'group' in grouped) sampleCell.append(element('span', grouped.group || 'Other', 'sample-group'));
        let badge = null;
        if (focusSet.has(record.SampleName)) {
          row.classList.add('focus');
          badge = element('span', focus.kind === 'mixed' ? badges.check_first : '與多數不同', 'tgt-badge attention');
          sampleCell.append(badge);
        }
        row.append(sampleCell, element('td', saved(record.RT), 'tgt-number'), element('td', savedArea(record.Area), 'tgt-number'), element('td', counted(record['Counted Detection'])));
        if (paired) {
          const istd = istdRecords[record.SampleName];
          const istdArea = element('td', istd ? savedArea(istd.Area) : '—', 'tgt-number tgt-istd');
          if (istd) {
            const outcome = counted(istd['Counted Detection']);
            if (outcome !== '已計入') istdArea.prepend(element('span', `ISTD ${outcome}`, 'tgt-badge'));
          }
          row.append(istdArea);
        }
        row.append(labelCell(record['依據'] || '—'), labelCell(record['疑點'] || ''));
        if (canLoadCurves) {
          const cell = element('td', undefined, 'tgt-action');
          const view = element('button', '看 XIC');
          view.type = 'button';view.setAttribute('aria-label', `看 ${record.SampleName} 的 ${item.title} XIC`);
          view.addEventListener('click', () => {
            const shown = rows.filter(entry => !entry.row.hidden).map(entry => entry.record.SampleName);
            onRequestCurves({item_id: item.id, sample_id: record.SampleName, opener: view, sample_ids: shown,
              notes: Object.fromEntries(rows.filter(entry => !entry.row.hidden).map(entry => [entry.record.SampleName, labelNote(entry.record)]))});
          });
          cell.append(view);
          row.append(cell);
        }
        body.append(row);
        return {record, row, badge};
      });
      const applyFilter = active => {
        for (const {record, row, badge} of rows) {
          row.hidden = !active.keep(record);
          if (badge) badge.hidden = active.key === 'focus';
        }
        for (const button of bar.children) button.setAttribute('aria-pressed', String(button.dataset.filter === active.key));
      };
      for (const filter of filters) {
        if (filter.key !== 'all' && !filter.count) continue;
        const button = element('button', `${filter.label}（${filter.count}）`);
        button.type = 'button';button.dataset.filter = filter.key;
        button.addEventListener('click', () => { applyFilter(filter); onFocusChange?.(filter.key === 'focus'); });
        bar.append(button);
      }
      if (bar.children.length > 1) section.append(bar);
      applyFilter(attentionOnly && filters[1].count ? filters[1] : filters[0]);
      table.append(thead, body);
      const scroll = element('div', undefined, 'tgt-table-scroll');scroll.append(table);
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
