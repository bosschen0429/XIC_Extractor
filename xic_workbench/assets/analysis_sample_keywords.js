import { esc, groupKey, study } from "./analysis_sample_groups.js";
export function bindSampleKeywords({ dialog, $, draft, groupColors, dot, onOpen, onApply }) {
  const proposal = new Map(), skipped = new Set(), decisions = new Map();
  const query = $("query"), preview = $("preview"), tags = $("tags");
  const terms = new Map(), expanded = new Map();
  let scope;
  const separators = /[,，、;；]/;
  function keywords(on) {
    for (const el of [$("rows"), $("stats").parentElement, dialog.querySelector(".head"),
      $("file-actions"), $("filter").parentElement, $("controls")]) el.hidden = on;
    dialog.querySelector(".sample-tools").classList.toggle("active", on);
    for (const el of [$("back"), $("terms"), $("matches"), $("kwActions")]) el.hidden = !on;
    $("title").textContent = on ? "關鍵字分組" : "調整樣本";
    $("kw").hidden = true;
    if (!on) return;
    onOpen();
    const samples = draft.rows.filter(study),
      n = samples.filter((r) => !r.excluded).length;
    $("kw").hidden = !n || n === samples.length;
    $("kw").innerHTML =
      `<option value="all">全部樣本 · ${samples.length}</option>` +
      `<option value="kept">已勾選 · ${n}</option>`;
    skipped.clear();
    decisions.clear();
    terms.clear();
    expanded.clear();
    query.value = $("filter").value;
    refreshScope();
    query.focus();
  }
  function addTerm(text) {
    const term = text.trim();
    if (term && !terms.has(term.toLowerCase())) terms.set(term.toLowerCase(), term);
  }
  function renderTags() {
    tags.innerHTML = [...terms].map(([key, term]) =>
      `<button type="button" data-key="${esc(key)}" aria-label="移除 ${esc(term)}">${esc(term)}<span aria-hidden="true">×</span></button>`
    ).join("");
    query.placeholder = terms.size ? "新增關鍵字" : "以逗號分隔關鍵字，例如 Tumor, Normal";
  }
  function update(commit = false) {
    const parts = query.value.split(separators);
    if (commit || parts.length > 1) {
      query.value = commit ? "" : parts.pop().trimStart();
      parts.forEach(addTerm);
    }
    renderTags();
    suggest();
  }
  function refreshScope() {
    scope = draft.rows.flatMap((r, i) =>
      study(r) && ($("kw").value === "all" || !r.excluded) ? [i] : []);
    const rows = scope.map(i => draft.rows[i]);
    const counts = new Map();
    for (const row of rows) {
      for (const part of new Set(row.parts)) {
        if (/^\d+$/.test(part)) continue;
        const key = part.toLowerCase();
        if (!counts.has(key)) counts.set(key, { part, count: 0 });
        counts.get(key).count++;
      }
    }
    const hints = [...counts.values()]
      .filter(({ count }) => count > 1 && count < scope.length)
      .sort((a, b) => b.count - a.count)
      .slice(0, 8)
      .map(({ part }) => {
        const n = rows.filter(r => r.raw_stem.toLowerCase().includes(part.toLowerCase())).length;
        return `<button type="button" data-term="${esc(part)}">${esc(part)} <span>${n}</span></button>`;
      });
    $("suggestions").innerHTML = hints.length ? "檔名片段" + hints.join("") : "";
    update();
  }
  function highlighted(file, terms) {
    const parts = [],
      low = file.toLowerCase();
    let from = 0;
    while (from < file.length) {
      const hits = terms
        .map((t) => [low.indexOf(t.toLowerCase(), from), t.length])
        .filter((a) => a[0] >= 0)
        .sort((a, b) => a[0] - b[0] || b[1] - a[1]);
      if (!hits.length) break;
      const [pos, n] = hits[0];
      parts.push(
        esc(file.slice(from, pos)),
        `<mark>${esc(file.slice(pos, pos + n))}</mark>`,
      );
      from = pos + n;
    }
    return parts.join("") + esc(file.slice(from));
  }
  function suggest() {
    const rows = draft.rows;
    const names = [...terms.values()];
    const pending = query.value.trim();
    if (pending && !terms.has(pending.toLowerCase())) names.push(pending);
    for (const button of $("suggestions").querySelectorAll("button"))
      button.hidden = terms.has(button.dataset.term.toLowerCase());
    const bins = names.map(() => []), other = [], amb = [];
    proposal.clear();
    $("matches").scrollTop = 0;
    if (!names.length) {
      preview.innerHTML = scope.length
        ? `<details><summary>查看樣本檔名<span>${scope.length} 針</span></summary>${files(scope)}</details>`
        : '<div class="empty">沒有可分組的樣本</div>';
      totals();
      return;
    }
    for (const i of scope) {
      const r = rows[i],
        low = r.raw_stem.toLowerCase();
      const found = names.filter((t) => low.includes(t.toLowerCase()));
      const distinct = found.filter(function hasIndependentMatch(t) {
        const k = t.toLowerCase();
        for (let p = low.indexOf(k); p >= 0; p = low.indexOf(k, p + 1)) {
          if (
            !found.some((v) => {
              if (v.length <= k.length) return false;
              const start = low.indexOf(
                v.toLowerCase(),
                Math.max(0, p + k.length - v.length),
              );
              return start >= 0 && start <= p;
            })
          )
            return true;
        }
        return false;
      });
      if (!distinct.length) {
        other.push(i);
        continue;
      }
      if (distinct.length > 1) {
        const chosen = distinct.find(t => t.toLowerCase() === decisions.get(i));
        if (chosen) proposal.set(i, chosen);
        const choices = distinct
          .map((t) => `<option ${t === chosen ? "selected" : ""}>${esc(t)}</option>`)
          .join("");
        amb.push(
          `<label><span>${highlighted(r.raw_stem, distinct)}</span><select class="resolve" data-i="${i}" aria-label="${esc(r.raw_stem)}"><option value="">保持原狀</option>${choices}</select></label>`,
        );
        continue;
      }
      const name = distinct[0];
      if (!skipped.has(i)) proposal.set(i, name);
      const previous =
        r.group && groupKey(r.group) !== groupKey(name)
          ? `<em>原組 ${esc(r.group)}</em>`
          : "";
      bins[names.indexOf(name)].push(
        `<label><input type="checkbox" ${skipped.has(i) ? "" : "checked"} data-i="${i}" value="${esc(name)}"><span>${highlighted(r.raw_stem, [name])}</span>${previous}</label>`,
      );
    }
    const compact = scope.length - other.length > 8 || amb.length > 0;
    const colors = groupColors(new Map(names.map((name, i) => [name, { selected: bins[i].length }])));
    const list = names.map((name, j) => {
      const open = expanded.get(name) ?? !compact;
      return `<div class="kwgroup">
        <input type="checkbox" aria-label="全選 ${esc(name)}" ${bins[j].length ? "" : "disabled"}>
        <details data-term="${esc(name)}" ${open && bins[j].length ? "open" : ""}>
          <summary>${dot(name, colors)}${esc(name)}<span class="kwcount"></span></summary>
          ${bins[j].join("") || '<div class="empty">沒有單獨命中的檔名</div>'}
        </details>
      </div>`;
    }).join("");
    const ambiguous = amb.length
      ? `<section class="ambig"><strong>符合多個關鍵字<span>${amb.length} 針</span></strong>${amb.join("")}</section>`
      : "";
    const unmatched = other.length
      ? `<details><summary>未命中<span>${other.length} 針</span></summary>${files(other)}</details>`
      : "";
    preview.innerHTML = `${ambiguous}<div class="kwheading">分組預覽<span id="sample-kwTotal" role="status"></span></div>${list}${unmatched}`;
    totals();
  }
  function files(ids) {
    const names = ids
      .map((i) => `<span>${esc(draft.rows[i].raw_stem)}</span>`)
      .join("");
    return `<div class="unmatched">${names}</div>`;
  }
  function totals() {
    const rows = draft.rows;
    const added = [...proposal.keys()].filter((i) => rows[i].excluded).length;
    const changed = [...proposal].filter(
      ([i, t]) => rows[i].group && groupKey(rows[i].group) !== groupKey(t),
    ).length;
    const groups = new Set([...proposal.values()].map(groupKey).filter(Boolean));
    const total = $("kwTotal");
    if (total) total.textContent = `${proposal.size} 針 · ${groups.size} 組`;
    $("kwNote").textContent = !total ? "比對檔名，不分大小寫" : [
      added && `新勾選 ${added} 針`, changed && `改組 ${changed} 針`,
    ].filter(Boolean).join(" · ");
    $("applyKw").disabled = !proposal.size;
    $("applyKw").textContent = added ? "勾選並分組" : "套用分組";
    const manual = new Map();
    for (const select of preview.querySelectorAll("select")) {
      if (select.value) manual.set(select.value, (manual.get(select.value) || 0) + 1);
    }
    for (const group of preview.querySelectorAll(".kwgroup")) {
      const box = group.querySelector("input");
      const n = group.querySelectorAll("label input:checked").length;
      const all = group.querySelectorAll("label input").length;
      box.checked = !!all && n === all;
      box.indeterminate = n > 0 && n < all;
      const assigned = manual.get(group.querySelector("details").dataset.term);
      const count = (n < all ? n + "/" : "") + all + " 針";
      group.querySelector(".kwcount").textContent = assigned
        ? (all ? count + " + " : "") + `手動指定 ${assigned} 針`
        : count;
    }
  }
  $("keywords").onclick = () => keywords(true);
  query.onpaste = e => {
    const text = e.clipboardData.getData("text/plain");
    if (!/[\r\n]/.test(text)) return;
    e.preventDefault();
    query.setRangeText(text.replace(/[\r\n]+/g, ","), query.selectionStart, query.selectionEnd, "end");
    update(true);
  };
  query.oninput = e => {
    if (!e.isComposing) update(e.inputType === "insertFromPaste");
  };
  query.onkeydown = e => {
    if (e.isComposing || e.ctrlKey || e.metaKey) return;
    if (e.key === "Enter") {
      e.preventDefault();
      update(true);
    } else if (e.key === "Backspace" && !query.value && terms.size) {
      e.preventDefault();
      terms.delete([...terms.keys()].pop());
      update();
    }
  };
  query.onblur = e => {
    if (tags.contains(e.relatedTarget)) return;
    if (query.value.trim()) {
      addTerm(query.value);
      query.value = "";
      renderTags();
    }
  };
  tags.onclick = e => {
    const button = e.target.closest("button");
    if (!button) return;
    terms.delete(button.dataset.key);
    update(true);
    query.focus();
  };
  $("suggestions").onclick = e => {
    const button = e.target.closest("button");
    if (!button) return;
    addTerm(button.dataset.term);
    update();
    query.focus();
  };
  $("back").onclick = $("cancelKw").onclick = () => {
    keywords(false);
    $("filter").focus();
  };
  $("kw").onchange = refreshScope;
  preview.onclick = e => {
    const details = e.target.closest("summary")?.parentElement;
    if (details?.hasAttribute("data-term")) expanded.set(details.dataset.term, !details.open);
  };
  preview.onchange = (e) => {
    const el = e.target;
    if (el.matches("select")) {
      const i = +el.dataset.i;
      decisions.set(i, el.value.toLowerCase());
      if (el.value) proposal.set(i, el.value);
      else proposal.delete(i);
    } else {
      const inputs = el.hasAttribute("data-i") ? [el] : el.closest(".kwgroup").querySelectorAll("label input");
      for (const input of inputs) {
        const i = +input.dataset.i;
        input.checked = el.checked;
        if (el.checked) {
          skipped.delete(i);
          proposal.set(i, input.value);
        } else {
          skipped.add(i);
          proposal.delete(i);
        }
      }
    }
    totals();
  };
  $("applyKw").onclick = () => {
    if (!proposal.size) return;
    keywords(false);
    $("filter").value = "";
    onApply(proposal);
    $("filter").focus();
  };

  return () => keywords(false);
}
