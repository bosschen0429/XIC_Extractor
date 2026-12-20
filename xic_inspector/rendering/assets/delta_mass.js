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
  const mass = value => value == null ? '—' : value.toLocaleString('en-US', {maximumFractionDigits:6});
  const signedMass = value => value == null ? '—' : `${value >= 0 ? '+' : '−'}${mass(Math.abs(value))}`;
  const signedMda = diffDa => {
    const mda = diffDa * 1000;
    if (Math.abs(mda) < 0.05) return '0.0 mDa';
    return `${mda > 0 ? '+' : '−'}${Math.abs(mda).toFixed(1)} mDa`;
  };
  const relShort = ratio => {
    const pct = ratio * 100;
    return pct.toLocaleString('en-US', {maximumFractionDigits: pct > 0 && pct < 10 ? 1 : 0});
  };
  const relExact = ratio => (ratio * 100).toLocaleString('en-US', {maximumFractionDigits: 1});
  const DIMMED = '0.38';
  const color = index => `var(--dm-series-${Math.min(index + 1, 4)})`;
  const dash = index => index === 0 ? '' : index === 1 ? '7 4' : index === 2 ? '2 3' : `${index * 3} 4 2 4`;
  const positionName = (saved, label) => {
    const name = label.toLowerCase();
    if (name === 'base' || name === 'light') return 'BASE';
    const plus = /^plus[_ ](.+)$/i.exec(label);
    if (plus) return `PLUS ${plus[1]}`;
    if (name === 'heavy') {
      const position = saved.positions.find(p => p.label === label);
      return position ? `PLUS ${number(position.delta_da)}` : 'PLUS';
    }
    return label;
  };
  const nlStatus = status => ({supported:'有支持', no_match:'未見支持', no_ms2:'無相關 MS2', no_spectrum:'缺少 spectrum', incomplete:'讀取不完整', no_peak_bounds:'缺少峰範圍', ambiguous:'峰歸屬不明', unresolved:'前驅或歸屬未確認'}[status] || status);
  const findings = saved => (saved.neutral_losses || []).filter(n => ['supported','ambiguous','unresolved','incomplete','no_peak_bounds','no_spectrum'].includes(n.status));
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
  function table(headers, rows, cls = 'sample-table dm-table') {
    const wrap = node('div', undefined, 'table-scroll'), result = node('table', undefined, cls);
    const head = node('tr'); headers.forEach(label => head.append(node('th', label)));
    const thead = node('thead'); thead.append(head); result.append(thead);
    const body = node('tbody');
    for (const values of rows) {
      const row = node('tr');
      values.forEach(value => {
        const cell = node('td');
        if (value instanceof Node) cell.append(value);
        else cell.textContent = value;
        row.append(cell);
      });
      body.append(row);
    }
    result.append(body); wrap.append(result); return wrap;
  }
  function nearest(values, target) {
    let lo = 0, hi = values.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (values[mid] < target) lo = mid; else hi = mid; }
    return Math.abs(values[lo] - target) <= Math.abs(values[hi] - target) ? lo : hi;
  }
  function bulletBar(index, label, observed, expected, maxVal) {
    const W = 168, H = 22, barY = 7, barH = 8;
    const obsPct = observed * 100, expPct = expected * 100;
    const toX = value => Math.max(0, (value / maxVal) * W);
    const ox = Math.max(3, toX(obsPct)), ex = toX(expPct);
    const r = Math.min(3.5, ox / 2);
    const over = obsPct > expPct + 0.5, under = obsPct < expPct - 0.5;
    const relDiff = expPct > 0 ? ((obsPct - expPct) / expPct) * 100 : 0;
    const diffText = Math.abs(relDiff) < 1 ? '吻合' : `${relDiff > 0 ? '+' : '−'}${Math.abs(relDiff).toFixed(0)}%`;
    const wrap = node('div', undefined, 'dm-env-cell');
    wrap.dataset.envLabel = label;
    wrap.dataset.envObserved = relExact(observed);
    wrap.dataset.envExpected = relExact(expected);
    wrap.dataset.envDiff = diffText;
    const svg = mark('svg', {viewBox:`0 0 ${W} ${H}`, height:H, preserveAspectRatio:'none', class:'dm-env-svg', 'aria-hidden':'true'});
    svg.append(mark('line', {x1:0, x2:W, y1:barY + barH / 2, y2:barY + barH / 2, class:'dm-env-guide'}));
    svg.append(mark('path', {d:`M0,${barY} H${ex.toFixed(1)} V${barY + barH} H0 Z`, class:under ? 'dm-env-expected is-under' : 'dm-env-expected'}));
    svg.append(mark('path', {d:`M0,${barY} H${(ox - r).toFixed(1)} A${r},${r} 0 0 1 ${ox.toFixed(1)},${barY + r} V${barY + barH - r} A${r},${r} 0 0 1 ${(ox - r).toFixed(1)},${barY + barH} H0 Z`, fill:color(index), class:'dm-env-actual'}));
    if (over && ox - ex > 3.5) svg.append(mark('line', {x1:ex.toFixed(1), x2:ex.toFixed(1), y1:barY - 0.5, y2:barY + barH + 0.5, class:'dm-env-spacer'}));
    svg.append(mark('line', {x1:ex.toFixed(1), x2:ex.toFixed(1), y1:2, y2:H - 2, class:'dm-env-target'}));
    const values = node('span', undefined, 'dm-env-values num');
    values.append(node('span', relShort(observed)), node('span', ` / ${relShort(expected)}`, 'dm-env-exp'));
    wrap.append(svg, values);
    return wrap;
  }

  function mount(container, item, {renderXic, onRequestXic}) {
    const saved = item.delta_mass, root = node('section', undefined, 'dm-review');
    const labelFor = label => positionName(saved, label);
    const nlResults = saved.neutral_losses || [];
    const charge = saved.charge || 1;
    container.replaceChildren(root);
    root.addEventListener('change', event => event.stopPropagation());

    const head = node('div', undefined, 'dm-head');
    const headMain = node('div', undefined, 'dm-head-main');
    headMain.append(node('h2', `m/z ${mass(saved.base_mz)} · ${charge}+ · ${number(saved.base_rt_apex_min)} min`));
    if (saved.status !== 'candidate') {
      headMain.append(node('span', rejectText(saved), 'dm-badge dm-badge-warn'));
    }
    if (saved.nl_status && !findings(saved).length) {
      const loss = saved.nl_loss ? `${saved.nl_loss.tag} · ${mass(saved.nl_loss.neutral_loss_da)} Da：` : '';
      const badgeCls = saved.nl_status === 'supported'
        ? 'dm-badge dm-badge-ok'
        : ['incomplete','no_peak_bounds','no_spectrum','ambiguous','unresolved'].includes(saved.nl_status)
          ? 'dm-badge dm-badge-warn'
          : 'dm-badge';
      const nlChip = node('span', `${loss}${nlStatus(saved.nl_status)}`, badgeCls);
      nlChip.setAttribute('aria-label', '中性丟失判讀');
      headMain.append(nlChip);
    }
    const headActions = node('div', undefined, 'dm-head-actions');
    if (saved.can_read_xic && onRequestXic) {
      const read = node('button', '讀取 XIC', 'primary dm-read-btn');
      read.type = 'button';
      read.dataset.idle = '';
      read.addEventListener('click', onRequestXic);
      headActions.append(read);
    }
    head.append(headMain, headActions);
    root.append(head);

    const chart = node('div', undefined, 'svg-container dm-xic');
    const unpinBtn = node('button', '解除聚焦 ×', 'dm-unpin');
    unpinBtn.type = 'button';
    unpinBtn.hidden = true;
    if (!saved.can_read_xic) {
      const chartArea = node('div', undefined, 'dm-chart-area');
      chartArea.append(chart, unpinBtn);
      root.append(chartArea);
    }

    const envelope = saved.envelope;
    const envelopeAvailable = envelope?.status === 'available';
    if (envelope && !envelopeAvailable) {
      const note = node('p', `Pt 包絡無法比較：${envelopeReason(envelope.reason, saved)}`, 'dm-limitation');
      note.setAttribute('aria-label', 'Pt 包絡比較');
      root.append(note);
    }

    const visibleFindings = findings(saved);
    const nlLossGroups = [];
    const nlLossKey = n => `${n.tag}\0${n.neutral_loss_da}`;
    for (const result of visibleFindings) {
      const key = nlLossKey(result);
      if (!nlLossGroups.some(g => g.key === key)) {
        nlLossGroups.push({key, tag: result.tag, loss: result.neutral_loss_da, label: `${result.tag} · ${mass(result.neutral_loss_da)} Da`});
      }
    }

    const massReference = saved.positions.reduce((a, b) => a.delta_da <= b.delta_da ? a : b);
    const envByLabel = new Map();
    let envMax = 115;
    if (envelopeAvailable) {
      envelope.position_labels.forEach((label, i) => {
        const obs = envelope.observed_relative[i], exp = envelope.expected_relative[i];
        envByLabel.set(label, {obs, exp});
        envMax = Math.max(envMax, obs * 100, exp * 100);
      });
      envMax *= 1.05;
    }

    const supportButtons = [];
    const positionRows = [], positionButtons = [];
    const posWrap = node('div', undefined, 'dm-pos-scroll');
    const posTable = node('table', undefined, 'dm-pos-table');
    posTable.setAttribute('aria-label', 'Delta Mass 位置');
    const posThead = node('thead'), posHeadRow = node('tr');
    const posTh = node('th'); posTh.append(node('span', '位置', 'sr-only')); posHeadRow.append(posTh);
    posHeadRow.append(node('th', 'm/z', 'num'));
    posHeadRow.append(node('th', 'Δm/z', 'num'));
    if (saved.can_read_xic) posHeadRow.append(node('th', '峰界 (min)', 'num'));
    if (envelopeAvailable) {
      const envTh = node('th', undefined, 'num dm-env-head');
      envTh.setAttribute('aria-label', 'Pt 包絡比較');
      envTh.append(node('span', envelope.model, 'dm-env-model'));
      const meta = node('span', ` 偏差 ${number(envelope.spread)} · C${envelope.carbon_count} · ${envelope.core_scan_count} scans`, 'dm-env-meta');
      meta.title = '1 為完全一致';
      envTh.append(meta);
      posHeadRow.append(envTh);
    }
    for (const group of nlLossGroups) {
      const nlTh = node('th', group.label, 'num dm-nl-col');
      nlTh.dataset.nlHeader = group.tag;
      posHeadRow.append(nlTh);
    }
    posThead.append(posHeadRow);
    posTable.append(posThead);

    const posTbody = node('tbody');
    saved.positions.forEach((p, index) => {
      const tr = node('tr', undefined, 'dm-pos-row');
      tr.dataset.posIndex = String(index);
      const name = labelFor(p.label);
      const hasCurve = Boolean(item.curves[index]?.raw_rts.length);

      const tdName = node('td', undefined, 'dm-pos-name');
      const id = node(hasCurve ? 'button' : 'span', undefined, hasCurve || saved.can_read_xic ? 'dm-pos-id' : 'dm-pos-id is-missing');
      id.append(swatch(index), node('span', name, 'dm-pos-label'));
      tdName.append(id);
      if (hasCurve) {
        id.type = 'button';
        id.setAttribute('aria-pressed', 'false');
        tr.classList.add('is-focusable');
      }
      positionButtons.push(hasCurve ? id : null);
      if (!saved.can_read_xic && !hasCurve) tdName.append(node('span', '無曲線', 'dm-pos-tag'));
      else if (p.position_status && !['pass', 'detected'].includes(p.position_status)) {
        tdName.append(node('span', p.position_status, 'dm-pos-tag is-warn'));
      }
      tr.append(tdName);

      const tdMz = node('td', undefined, 'num');
      tdMz.append(p.feature_mz != null ? mass(p.feature_mz) : node('span', `設定 ${mass(p.expected_mz)}`, 'dm-muted'));
      if (p.feature_mz != null && p.feature_mz !== p.expected_mz) tdMz.title = `擷取 m/z ${mass(p.expected_mz)}`;
      tr.append(tdMz);

      const tdGap = node('td', undefined, 'num dm-pos-gap');
      if (p === massReference) {
        tdGap.append(node('span', '—', 'dm-muted'));
      } else {
        const expectedGap = (p.delta_da - massReference.delta_da) / charge;
        const gapLabel = saved.positions.length === 2 ? 'Δm/z' : `Δm/z ${name} − ${labelFor(massReference.label)}`;
        tdGap.setAttribute('aria-label', gapLabel);
        tdGap.title = `設定 ${signedMass(expectedGap)}`;
        if (p.feature_mz != null && massReference.feature_mz != null) {
          const measuredGap = p.feature_mz - massReference.feature_mz;
          tdGap.append(node('span', signedMass(measuredGap)), node('span', ` (${signedMda(measuredGap - expectedGap)})`, 'dm-gap-err'));
        } else {
          tdGap.append(node('span', `設定 ${signedMass(expectedGap)}`, 'dm-muted'));
        }
      }
      tr.append(tdGap);

      if (saved.can_read_xic) {
        tr.append(node('td', p.peak_rt_window ? p.peak_rt_window.map(number).join('–') : '—', 'num dm-muted'));
      }

      if (envelopeAvailable) {
        const tdEnv = node('td', undefined, 'num dm-env-td');
        const entry = envByLabel.get(p.label);
        if (entry) tdEnv.append(bulletBar(index, name, entry.obs, entry.exp, envMax));
        else tdEnv.append(node('span', '—', 'dm-muted'));
        tr.append(tdEnv);
      }

      for (const group of nlLossGroups) {
        const tdNl = node('td', undefined, 'num dm-nl-td');
        const result = nlResults.find(n => n.position_label === p.label && nlLossKey(n) === group.key);
        if (!result) {
          tdNl.append(node('span', '—', 'dm-muted'));
        } else {
          const matches = result.matches.filter(m => m.status === 'supported');
          if (result.status === 'supported' && matches.length) {
            const count = new Set(matches.map(m => m.scan_number)).size;
            const btn = node('button', count > 1 ? `有支持 (${count})` : '有支持', 'dm-nl-support');
            btn.type = 'button';
            btn.setAttribute('aria-label', `${name} · ${result.tag}：有 NL 支持（${count}）`);
            btn.setAttribute('aria-pressed', 'false');
            btn.addEventListener('click', event => {
              event.stopPropagation();
              if (activeNl === result) closeSupport();
              else showSupport(result);
            });
            supportButtons.push([btn, result]);
            tdNl.append(btn);
          } else {
            tdNl.append(node('span', nlStatus(result.status), ['no_match', 'no_ms2'].includes(result.status) ? 'dm-muted' : 'dm-nl-limit'));
          }
        }
        tr.append(tdNl);
      }

      posTbody.append(tr);
      positionRows.push(tr);
    });
    posTable.append(posTbody);
    posWrap.append(posTable);
    root.append(posWrap);

    const advanced = node('details', undefined, 'dm-advanced');
    advanced.append(node('summary', '詳細資料'));
    const savedPositionsTable = table(
      ['位置 · 設定 ΔDa', 'XIC 擷取 m/z', '保存狀態', 'Feature 峰界 (min)'],
      saved.positions.map(p => [
        `${labelFor(p.label)} · ${number(p.delta_da)}`, number(p.expected_mz),
        p.position_status, p.peak_rt_window?.map(number).join('–') || '—',
      ]),
    );
    savedPositionsTable.setAttribute('aria-label', '保存的 Delta Mass 位置證據');
    advanced.append(node('h3', 'Delta Mass 位置證據'), savedPositionsTable);

    if (saved.can_read_xic) {
      root.append(advanced);
      return {destroy() { root.remove(); }};
    }

    const ms2 = node('section', undefined, 'dm-ms2');
    ms2.hidden = true;
    const ms2Head = node('div', undefined, 'dm-ms2-head');
    const ms2TitleGroup = node('div', undefined, 'dm-ms2-title');
    const ms2Heading = node('h3', 'MS2', 'dm-nl-measurement');
    ms2Heading.tabIndex = -1;
    const ms2Meta = node('span', '', 'dm-ms2-meta num');
    ms2TitleGroup.append(ms2Heading, ms2Meta);
    const ms2Controls = node('div', undefined, 'dm-ms2-controls');
    const supportNav = node('div', undefined, 'dm-support-nav');
    supportNav.hidden = true;
    const previous = node('button', '‹');
    previous.type = 'button';
    previous.setAttribute('aria-label', '上一筆支持');
    const supportIndex = node('span', '', 'num');
    const next = node('button', '›');
    next.type = 'button';
    next.setAttribute('aria-label', '下一筆支持');
    supportNav.append(previous, supportIndex, next);
    const ms2Close = node('button', '×', 'dm-ms2-close');
    ms2Close.type = 'button';
    ms2Close.setAttribute('aria-label', '關閉 MS2');
    ms2Controls.append(supportNav, ms2Close);
    ms2Head.append(ms2TitleGroup, ms2Controls);
    const spectrum = node('div', undefined, 'dm-spectrum');
    ms2.append(ms2Head, spectrum);
    root.append(ms2);

    if (saved.ms2_read_errors.length) {
      const failures = node('details', undefined, 'dm-errors');
      failures.append(node('summary', `${saved.ms2_read_errors.length} 筆 MS2 讀取錯誤`));
      failures.append(table(['Scan', '時間窗 (min)', '錯誤'], saved.ms2_read_errors.map(e => [String(e.scan_number), e.requested_rt_window.map(number).join('–'), e.message])));
      root.append(failures);
    }

    const rawTable = node('details', undefined, 'dm-data');
    rawTable.append(node('summary', 'XIC 數值'));
    const rawRows = node('div');
    rawTable.append(rawRows);
    const spectrumDetails = node('div');
    const provenance = node('details', undefined, 'dm-provenance');
    provenance.append(node('summary', '來源與擷取設定'));
    provenance.append(table(['項目', '內容'], [
      ['Candidate', saved.candidate_id], ['電荷', `${charge}+`], ['保存狀態', saved.status], ['保存原因', saved.reject_reason || '—'],
      ['方法', saved.method_label],
      ['Discovery', saved.discovery_directory], ['本次 RAW', saved.raw_file || '—'],
      ['RAW 對應', '依樣本名稱選檔；未驗證是否為原分析檔'],
      ['m/z tolerance', `${number(saved.xic_ppm)} ppm`],
      ['RT 視窗', saved.rt_window.map(number).join('–') + ' min'],
    ]));
    advanced.append(rawTable, spectrumDetails, provenance);
    root.append(advanced);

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
    let windowRange = [...saved.rt_window], selectedScan = null, width = 0, activeNl = null, supportMatches = [], supportCursor = 0;
    let hoverIndex = null, pinnedIndex = null;

    const focusedIndex = () => hoverIndex ?? pinnedIndex;

    function applyFocus() {
      const focused = focusedIndex();
      const nlPosIndex = activeNl ? saved.positions.findIndex(p => p.label === activeNl.position_label) : -1;
      const svg = chart.querySelector('svg');
      if (svg) {
        svg.querySelectorAll('polyline[data-position-label]').forEach((line, idx) => {
          const posIdx = saved.positions.findIndex(p => p.label === line.dataset.positionLabel);
          const i = posIdx >= 0 ? posIdx : idx;
          const dim = focused != null && focused !== i;
          line.style.opacity = dim ? DIMMED : '0.94';
          line.style.strokeWidth = dim ? '1.5' : focused === i ? '2.6' : '';
        });
        svg.querySelectorAll('circle[data-position-label]').forEach(circle => {
          const i = saved.positions.findIndex(p => p.label === circle.dataset.positionLabel);
          if (i < 0) return;
          circle.style.opacity = focused != null && focused !== i ? DIMMED : '1';
        });
        svg.querySelectorAll('[data-dm-bound]').forEach(group => {
          const i = Number(group.dataset.dmBound);
          group.style.display = (focused != null ? i === focused : i === nlPosIndex) ? '' : 'none';
        });
        const candidateBand = svg.querySelector('[data-dm-candidate-peak] rect');
        if (candidateBand) candidateBand.style.display = focused == null && nlPosIndex < 0 ? '' : 'none';
      }
      positionRows.forEach((row, i) => {
        row.classList.toggle('is-hovered', hoverIndex === i);
        row.classList.toggle('is-pinned', pinnedIndex === i);
        row.classList.toggle('is-dimmed', focused != null && focused !== i);
        positionButtons[i]?.setAttribute('aria-pressed', String(pinnedIndex === i));
      });
      unpinBtn.hidden = pinnedIndex == null;
    }

    function hideTooltip() {
      tooltip.hidden = true;
    }

    function hideXicReadout() {
      chart.querySelectorAll('[data-dm-crosshair], [data-dm-focus-dot]').forEach(element => { element.style.display = 'none'; });
      hideTooltip();
    }

    function placeTooltip(clientX, clientY) {
      const box = root.getBoundingClientRect();
      tooltip.hidden = false;
      let left = clientX - box.left + 14;
      let top = clientY - box.top + 14;
      if (left + tooltip.offsetWidth > box.width - 8) left = clientX - box.left - tooltip.offsetWidth - 14;
      if (top + tooltip.offsetHeight > box.height - 8) top = clientY - box.top - tooltip.offsetHeight - 14;
      tooltip.style.left = `${Math.max(8, left)}px`;
      tooltip.style.top = `${Math.max(8, top)}px`;
    }

    function showTooltipContent(nodes, clientX, clientY, announceText) {
      tooltip.replaceChildren(...nodes);
      placeTooltip(clientX, clientY);
      if (announceText !== undefined) liveStatus.textContent = announceText;
    }

    positionRows.forEach((row, idx) => {
      if (!positionButtons[idx]) return;
      row.addEventListener('pointerenter', () => { hoverIndex = idx; applyFocus(); });
      row.addEventListener('pointerleave', () => { if (hoverIndex === idx) { hoverIndex = null; applyFocus(); } });
      row.addEventListener('click', () => {
        positionButtons[idx].focus({preventScroll:true});
        pinnedIndex = pinnedIndex === idx ? null : idx;
        applyFocus();
      });
    });

    posTable.querySelectorAll('.dm-env-cell').forEach(cell => {
      cell.addEventListener('pointermove', event => {
        const title = node('strong', cell.dataset.envLabel);
        const detail = node('span', `實測 ${cell.dataset.envObserved} · 預期 ${cell.dataset.envExpected}（${cell.dataset.envDiff}）`);
        showTooltipContent([title, detail], event.clientX, event.clientY);
      });
      cell.addEventListener('pointerleave', hideTooltip);
    });

    unpinBtn.addEventListener('click', () => {
      positionButtons[pinnedIndex]?.focus({preventScroll:true});
      pinnedIndex = null;
      applyFocus();
    });
    const onEscape = event => {
      if (event.key === 'Escape' && pinnedIndex != null) {
        pinnedIndex = null;
        applyFocus();
      }
    };
    root.addEventListener('keydown', onEscape);

    function closeSupport() {
      supportButtons.find(([, answer]) => answer === activeNl)?.[0].focus({preventScroll:true});
      activeNl = null;
      selectedScan = null;
      supportMatches = [];
      supportButtons.forEach(([button]) => button.setAttribute('aria-pressed', 'false'));
      setWindow([...saved.rt_window]);
    }

    function showSupport(result) {
      activeNl = result;
      supportMatches = result.matches.filter(m => m.status === 'supported').slice().sort((a, b) => a.scan_number - b.scan_number);
      supportCursor = 0;
      supportButtons.forEach(([button, answer]) => button.setAttribute('aria-pressed', String(answer === result)));
      selectedScan = supportMatches[0].scan_number;
      const bounds = saved.positions.find(p => p.label === result.position_label)?.peak_rt_window;
      if (bounds) {
        const padding = Math.max(.03, (bounds[1] - bounds[0]) * .15);
        setWindow([Math.max(saved.rt_window[0], bounds[0] - padding), Math.min(saved.rt_window[1], bounds[1] + padding)]);
      } else setWindow([...saved.rt_window]);
      ms2.scrollIntoView({block:'nearest'});
      ms2Heading.focus({preventScroll:true});
    }

    function stepSupport(delta) {
      supportCursor = Math.max(0, Math.min(supportMatches.length - 1, supportCursor + delta));
      selectedScan = supportMatches[supportCursor].scan_number;
      if (!saved.spectra.some(s => s.scan_number === selectedScan && s.rt_min >= windowRange[0] && s.rt_min <= windowRange[1])) {
        setWindow([...saved.rt_window]);
      } else {
        drawSpectrum();
        drawXic();
      }
    }
    previous.addEventListener('click', () => stepSupport(-1));
    next.addEventListener('click', () => stepSupport(1));
    ms2Close.addEventListener('click', closeSupport);

    function updateRawTable() {
      if (!rawTable.open) return;
      rawRows.replaceChildren(table(['位置', 'RT (min)', '原始強度'], item.curves.flatMap(curve => curve.raw_rts.flatMap((rt, i) =>
        rt >= windowRange[0] && rt <= windowRange[1] ? [[labelFor(curve.position_label), String(rt), String(curve.raw_intensities[i])]] : [],
      ))));
    }
    rawTable.addEventListener('toggle', updateRawTable);

    function showXicAt(svg, rt, focusPosIndex, anchorX, anchorY) {
      const d = svg.dataset, lo = +d.domainStart, hi = +d.domainEnd;
      const cx = +d.chartLeft + (rt - lo) / (hi - lo) * +d.chartWidth;
      let crosshair = svg.querySelector('[data-dm-crosshair]');
      if (!crosshair) {
        crosshair = mark('line', {'data-dm-crosshair':true, stroke:'var(--subtle)', 'stroke-width':1, 'pointer-events':'none'});
        svg.append(crosshair);
      }
      for (const [key, value] of Object.entries({x1:cx, x2:cx, y1:+d.chartTop, y2:+d.chartTop + +d.chartHeight})) crosshair.setAttribute(key, value);
      crosshair.style.display = '';

      let dot = svg.querySelector('[data-dm-focus-dot]');
      if (!dot) {
        dot = mark('circle', {'data-dm-focus-dot':true, r:3.8, fill:'var(--surface)', 'stroke-width':2.2, 'pointer-events':'none'});
        svg.append(dot);
      }

      const rows = [];
      const plain = [];
      let dotY = null;
      const headNode = node('strong', `RT ${number(rt)} min`);
      item.curves.forEach(c => {
        if (!c.raw_rts.length) return;
        const idx = nearest(c.raw_rts, rt);
        const rtVal = c.raw_rts[idx], intVal = c.raw_intensities[idx];
        const posName = labelFor(c.position_label);
        const isNearest = focusPosIndex != null && c.position_index === focusPosIndex;
        if (isNearest) {
          const lowY = +d.signalLow, highY = +d.signalHigh;
          dotY = +d.chartTop + +d.chartHeight - (intVal - lowY) / (highY - lowY || 1) * +d.chartHeight;
          dot.setAttribute('stroke', color(c.position_index));
          dot.setAttribute('cx', cx);
          dot.setAttribute('cy', dotY);
          dot.style.display = '';
        }
        const row = node('span', undefined, isNearest ? 'dm-tip-row is-active' : 'dm-tip-row');
        const idSpan = node('span', undefined, 'dm-tip-id');
        idSpan.append(swatch(c.position_index, 14), document.createTextNode(posName));
        row.append(idSpan, node('span', `${rtVal === rt ? '' : `RT ${number(rtVal)} · `}${scientific(intVal)}`));
        rows.push(row);
        plain.push(`${posName}: RT ${number(rtVal)} · ${scientific(intVal)}`);
      });
      if (dotY == null) dot.style.display = 'none';

      let tx = anchorX, ty = anchorY;
      if (tx == null || ty == null) {
        const box = svg.getBoundingClientRect();
        const scaleX = box.width / (svg.viewBox.baseVal.width || 1);
        tx = box.left + cx * scaleX;
        ty = box.top + (+d.chartTop + 20) * scaleX;
      }
      showTooltipContent([headNode, ...rows], tx, ty, plain.join('　'));
    }

    function drawXic() {
      hideTooltip();
      width = Math.max(320, chart.clientWidth);
      renderXic(chart, windowRange, width, xicPresentation);
      const svg = chart.querySelector('svg');
      if (!svg) return;
      svg.setAttribute('tabindex', '0');
      svg.setAttribute('aria-label', 'Delta Mass 原始 XIC；左右鍵查看 scan');
      const d = svg.dataset, lo = +d.domainStart, hi = +d.domainEnd;
      const x = value => +d.chartLeft + (value - lo) / (hi - lo) * +d.chartWidth;
      const top = +d.chartTop, bottom = +d.chartTop + +d.chartHeight;
      const lowY = +d.signalLow, highY = +d.signalHigh;
      const y = value => bottom - (value - lowY) / (highY - lowY || 1) * +d.chartHeight;

      const boundsLayer = mark('g', {'aria-hidden':'true', 'pointer-events':'none'});
      const apex = saved.base_rt_apex_min;
      const candidatePeak = mark('g', {'data-dm-candidate-peak':true});
      const peakWindows = saved.positions.map(p => p.peak_rt_window).filter(Boolean);
      const peakStart = Math.max(lo, Math.min(...peakWindows.map(w => w[0])));
      const peakEnd = Math.min(hi, Math.max(...peakWindows.map(w => w[1])));
      if (peakEnd > peakStart) candidatePeak.append(mark('rect', {x:x(peakStart), y:top, width:x(peakEnd) - x(peakStart), height:bottom - top, fill:'var(--accent)', opacity:'0.1'}));
      if (apex >= lo && apex <= hi) candidatePeak.append(mark('line', {x1:x(apex), x2:x(apex), y1:top, y2:bottom, stroke:'var(--subtle)', 'stroke-dasharray':'2 4', 'data-dm-apex':apex}));
      boundsLayer.append(candidatePeak);
      const activeNlPos = activeNl?.position_label;
      saved.positions.forEach((p, idx) => {
        const bounds = p.peak_rt_window;
        if (!bounds || bounds[1] < lo || bounds[0] > hi) return;
        const g = mark('g', {'data-dm-bound':idx, style:'display:none'});
        const bx1 = x(Math.max(lo, bounds[0])), bx2 = x(Math.min(hi, bounds[1]));
        g.append(mark('rect', {x:bx1, y:top, width:Math.max(2, bx2 - bx1), height:bottom - top, fill:color(idx), opacity:'0.08'}));
        bounds.forEach(rt => {
          if (rt < lo || rt > hi) return;
          const attrs = {x1:x(rt), x2:x(rt), y1:top, y2:bottom, stroke:color(idx), 'stroke-dasharray':'4 4', opacity:'0.55'};
          if (p.label === activeNlPos) attrs['data-nl-boundary'] = rt;
          g.append(mark('line', attrs));
        });
        boundsLayer.append(g);
      });
      svg.insertBefore(boundsLayer, svg.querySelector('polyline'));

      const ticks = mark('g', {'aria-label':'MS2 時間點'});
      const evidenceScans = new Set((activeNl ? [activeNl] : nlResults).flatMap(n => n.matches.filter(m => m.status === 'supported').map(m => m.scan_number)));
      const visibleScans = saved.spectra.filter(scan => scan.rt_min >= lo && scan.rt_min <= hi && evidenceScans.has(scan.scan_number)).sort((a, b) => a.rt_min - b.rt_min);
      for (const [index, scan] of visibleScans.entries()) {
        const active = scan.scan_number === selectedScan;
        const tx = x(scan.rt_min);
        const tick = mark('line', {
          x1:tx, x2:tx, y1:top, y2:active ? bottom : top + 12,
          stroke:active ? 'var(--accent)' : 'var(--subtle)',
          'stroke-width':active ? 2 : 1.3,
          'pointer-events':'none',
          'data-ms2-scan':scan.scan_number,
        });
        const marker = mark('polygon', {
          points:`${tx - 3.5},${top} ${tx + 3.5},${top} ${tx},${top + 5.5}`,
          fill:active ? 'var(--accent)' : 'var(--subtle)',
          'pointer-events':'none',
        });
        const left = Math.max(tx - 7, index ? x((visibleScans[index - 1].rt_min + scan.rt_min) / 2) : +d.chartLeft);
        const right = Math.min(tx + 7, index + 1 < visibleScans.length ? x((scan.rt_min + visibleScans[index + 1].rt_min) / 2) : +d.chartLeft + +d.chartWidth);
        const hit = mark('rect', {
          x:left, y:top, width:Math.max(0, right - left), height:24,
          fill:'transparent', 'data-ms2-scan':scan.scan_number,
        });
        hit.append(mark('title', {}, `MS2 #${scan.scan_number} · RT ${number(scan.rt_min)} · precursor ${number(scan.precursor_mz)}`));
        ticks.append(tick, marker, hit);
      }
      svg.append(ticks);

      const visibleScansByCurve = item.curves.map(c => ({
        position: c.position_index,
        scans: c.raw_rts.map((rt, i) => ({rt, intensity: c.raw_intensities[i]})).filter(s => s.rt >= lo && s.rt <= hi),
      }));
      function probe(event) {
        const box = svg.getBoundingClientRect();
        const vx = (event.clientX - box.left) / box.width * svg.viewBox.baseVal.width;
        const vy = (event.clientY - box.top) / box.height * svg.viewBox.baseVal.height;
        if (vx < +d.chartLeft || vx > +d.chartLeft + +d.chartWidth || vy < top || vy > bottom) return null;
        const target = lo + (vx - +d.chartLeft) / +d.chartWidth * (hi - lo);
        let found = null, minGap = Infinity;
        visibleScansByCurve.forEach(({position, scans}) => {
          if (!scans.length) return;
          const scan = scans[nearest(scans.map(s => s.rt), target)];
          const gap = Math.abs(vy - y(scan.intensity));
          if (gap < minGap) { minGap = gap; found = {rt: scan.rt, nearestPos: position}; }
        });
        return found;
      }

      svg.addEventListener('click', event => {
        const scan = event.target.closest('[data-ms2-scan]');
        if (scan) {
          const id = Number(scan.dataset.ms2Scan), index = supportMatches.findIndex(m => m.scan_number === id);
          if (activeNl && index >= 0) { supportCursor = index; selectedScan = id; drawSpectrum(); drawXic(); }
          else {
            const result = nlResults.find(n => n.matches.some(m => m.status === 'supported' && m.scan_number === id));
            if (result) {
              showSupport(result);
              supportCursor = supportMatches.findIndex(m => m.scan_number === id);
              selectedScan = id; drawSpectrum(); drawXic();
            }
          }
          return;
        }
        const hit = probe(event);
        if (hit && hit.nearestPos != null) {
          pinnedIndex = pinnedIndex === hit.nearestPos ? null : hit.nearestPos;
          applyFocus();
        }
      });

      svg.addEventListener('pointermove', event => {
        const scanEl = event.target.closest('[data-ms2-scan]');
        if (scanEl) {
          const id = Number(scanEl.dataset.ms2Scan);
          const scan = saved.spectra.find(s => s.scan_number === id);
          if (scan) {
            showTooltipContent([
              node('strong', `MS2 #${scan.scan_number}`),
              node('span', `RT ${number(scan.rt_min)} min · m/z ${mass(scan.precursor_mz)}`),
            ], event.clientX, event.clientY);
          }
          return;
        }
        const hit = probe(event);
        if (!hit) {
          hideXicReadout();
          if (hoverIndex != null) { hoverIndex = null; applyFocus(); }
          return;
        }
        if (hoverIndex !== hit.nearestPos) { hoverIndex = hit.nearestPos; applyFocus(); }
        showXicAt(svg, hit.rt, hit.nearestPos, event.clientX, event.clientY);
      });

      svg.addEventListener('pointerleave', () => {
        hideXicReadout();
        if (hoverIndex != null) { hoverIndex = null; applyFocus(); }
      });
      svg.addEventListener('blur', hideXicReadout);

      const scanRts = [...new Set(item.curves.flatMap(c => c.raw_rts).filter(rt => rt >= lo && rt <= hi))].sort((a, b) => a - b);
      let cursor = 0;
      svg.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight'].includes(event.key) || !scanRts.length) return;
        event.preventDefault(); event.stopPropagation();
        cursor = Math.max(0, Math.min(scanRts.length - 1, cursor + (event.key === 'ArrowRight' ? 1 : -1)));
        showXicAt(svg, scanRts[cursor], focusedIndex());
      });
      applyFocus();
      updateRawTable();
    }

    function setWindow(next) {
      windowRange = next;
      drawXic();
      drawSpectrum();
    }

    function drawSpectrum() {
      spectrum.replaceChildren();
      spectrumDetails.replaceChildren();
      ms2Meta.textContent = '';
      ms2Heading.textContent = activeNl ? 'NL 證據' : 'MS2';
      ms2Heading.setAttribute('aria-label', ms2Heading.textContent);
      ms2.hidden = selectedScan == null;
      supportNav.hidden = !activeNl || supportMatches.length <= 1;
      supportIndex.textContent = supportMatches.length > 1 ? `${supportCursor + 1} / ${supportMatches.length}` : '';
      previous.disabled = supportCursor === 0;
      next.disabled = supportCursor === supportMatches.length - 1;
      if (selectedScan == null) return;

      const scan = saved.spectra.find(s => s.scan_number === selectedScan);
      if (!scan) {
        if (activeNl) spectrum.append(node('p', `支持紀錄 #${selectedScan} 缺少 spectrum。`, 'dm-limitation'));
        return;
      }

      const match = activeNl ? supportMatches[supportCursor] : null;
      if (match) {
        const basis = {parent_ms1:'parent MS1', scan_precursor:'scan precursor', scan_monoisotopic:'monoisotopic precursor'}[match.reference_source] || match.reference_source;
        ms2Heading.textContent = `${labelFor(activeNl.position_label)} · 實測 NL ${mass(match.observed_loss_da)} Da`;
        ms2Meta.textContent = `${mass(match.precursor_mz)} → ${mass(match.product_mz)} · ${number(match.product_base_ratio * 100)}% · #${scan.scan_number} (${number(scan.rt_min)} min)`;
        spectrumDetails.append(node('p', `Scan #${scan.scan_number} · RT ${number(scan.rt_min)} min · 前驅 ${mass(match.precursor_mz)}（${basis}） → 產物 ${mass(match.product_mz)} · 產物 / base peak ${number(match.product_base_ratio * 100)}%`, 'dm-nl-detail'));
      } else {
        ms2Meta.textContent = `#${scan.scan_number} · RT ${number(scan.rt_min)} min · precursor ${mass(scan.precursor_mz)}`;
      }
      const meta = scan.precursor_metadata;
      if (meta) {
        spectrumDetails.append(node('p', `Monoisotopic m/z ${number(meta.monoisotopic_mz)} · charge ${number(meta.charge)} · isolation ${number(meta.isolation_width_da)} Da · offset ${number(meta.isolation_offset_da)} Da`, 'dm-muted-line'));
      }
      if (!scan.mz.length) { spectrum.append(node('p', '此 scan 沒有 spectrum 點。', 'dm-limitation')); return; }

      const W = Math.max(320, chart.clientWidth), H = 215, L = 62, R = W - 26, T = match ? 36 : 22, B = H - 38;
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
      const highlight = mark('line', {stroke:'var(--ink)', 'stroke-width':3, 'pointer-events':'none', style:'display:none'});
      svg.append(highlight);

      if (match) {
        const index = scan.mz.indexOf(match.product_mz);
        if (index >= 0) {
          const px = x(match.product_mz), py = y(scan.intensity[index]);
          const product = mark('line', {x1:px, x2:px, y1:B, y2:py, stroke:'var(--accent)', 'stroke-width':2.8, 'data-nl-product-mz':match.product_mz});
          product.append(mark('title', {}, `NL 實測產物 m/z ${match.product_mz}`));
          svg.append(product);
          svg.append(mark('circle', {cx:px, cy:py, r:3.5, fill:'var(--accent)', 'pointer-events':'none'}));
          const anchor = px > R - 95 ? 'end' : px < L + 95 ? 'start' : 'middle';
          svg.append(mark('text', {x:px, y:16, 'text-anchor':anchor, 'font-weight':600, fill:'var(--ink)', 'data-nl-product-label':true}, `NL 產物 m/z ${mass(match.product_mz)}`));
          svg.append(mark('path', {d:`M${px},22 L${px},${Math.max(24, py - 5)}`, fill:'none', stroke:'var(--accent)', 'stroke-dasharray':'2 2', 'pointer-events':'none', 'data-nl-leader':true}));
        } else {
          spectrum.append(node('p', '保存的 NL 產物不在此 spectrum。', 'dm-limitation'));
        }
      }

      function showPeak(index, clientX, clientY) {
        const mz = scan.mz[index], intensity = scan.intensity[index];
        const px = x(mz), py = y(intensity);
        for (const [key, value] of Object.entries({x1:px, x2:px, y1:B, y2:py})) highlight.setAttribute(key, value);
        highlight.style.display = '';
        let tx = clientX, ty = clientY;
        if (tx == null || ty == null) {
          const box = svg.getBoundingClientRect();
          const scaleX = box.width / (svg.viewBox.baseVal.width || 1);
          tx = box.left + px * scaleX;
          ty = box.top + py * scaleX;
        }
        const isProd = match && mz === match.product_mz;
        const detail = `${scientific(intensity)}${isProd ? ` · NL 產物 (${number(match.product_base_ratio * 100)}%)` : ''}`;
        showTooltipContent([node('strong', `m/z ${mass(mz)}`), node('span', detail)], tx, ty, `m/z ${mz} · 原始強度 ${scientific(intensity)}`);
      }

      svg.addEventListener('pointermove', event => {
        const box = svg.getBoundingClientRect();
        const vx = (event.clientX - box.left) / box.width * W;
        if (vx < L || vx > R) { highlight.style.display = 'none'; hideTooltip(); return; }
        const target = lo + (vx - L) / (R - L) * (hi - lo);
        let index = 0;
        scan.mz.forEach((mz, i) => { if (Math.abs(mz - target) < Math.abs(scan.mz[index] - target)) index = i; });
        showPeak(index, event.clientX, event.clientY);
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

      const values = node('details', undefined, 'dm-data');
      values.append(node('summary', 'Spectrum 數值'));
      values.addEventListener('toggle', () => {
        if (values.open && values.children.length === 1) {
          values.append(table(['m/z', '原始強度'], scan.mz.map((mz, i) => [String(mz), String(scan.intensity[i])])));
        }
      });
      spectrumDetails.append(values);
    }

    setWindow(windowRange);
    const observer = new ResizeObserver(() => {
      if (Math.max(320, chart.clientWidth) !== width) { drawXic(); drawSpectrum(); }
    });
    observer.observe(chart);
    return {destroy() { observer.disconnect(); root.remove(); }};
  }
  window.XicInspectorDeltaMass = Object.freeze({mount});
})();
