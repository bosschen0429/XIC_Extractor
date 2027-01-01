import { esc, groupKey, study } from "./analysis_sample_groups.js";
export function bindSampleKeywords({ dialog, $, draft, onOpen, onApply }) {
  const proposal = new Map(),
    skipped = new Set();
  function keywords(on) {
    for (const el of [$("rows"), $("stats").parentElement, dialog.querySelector(".head")]) el.hidden = on;
    dialog.querySelector(".sample-tools").classList.toggle("active", on);
    for (const el of [$("kw"), $("matches"), $("kwActions")]) el.hidden = !on;
    $("file-actions").hidden = on;
    $("filter").hidden = on;
    $("query").hidden = !on;
    if (!on) {
      $("query").value = "";
      return;
    }
    onOpen();
    const samples = draft.rows.filter(study),
      n = samples.filter((r) => !r.excluded).length;
    $("kw").innerHTML =
      `<option value="all">全部 Sample · ${samples.length}</option>` +
      (n ? `<option value="kept">已勾選的 Sample · ${n}</option>` : "");
    skipped.clear();
    suggest();
    $("query").focus();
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
    const scope = rows
      .map((_, i) => i)
      .filter(
        (i) => study(rows[i]) && ($("kw").value === "all" || !rows[i].excluded),
      );
    const names = [
      ...new Map(
        $("query")
          .value.split(/[,，、;；]/)
          .map((s) => s.trim())
          .filter(Boolean)
          .map((t) => [t.toLowerCase(), t]),
      ).values(),
    ];
    const bins = names.map(() => []),
      other = [],
      amb = [];
    proposal.clear();
    const view = $("matches");
    view.scrollTop = 0;
    if (!names.length) {
      view.innerHTML =
        draft.tree
          .map((f) => {
            const a = f.ids.filter((i) => scope.includes(i));
            return a.length
              ? `<details ${scope.length < 30 ? "open" : ""}><summary>${esc(f.name)}　${a.length} 針</summary>${files(a)}</details>`
              : "";
          })
          .join("") || '<div class="empty">沒有 Sample</div>';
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
        const choices = distinct
          .map((t) => `<option>${esc(t)}</option>`)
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
    const cards = names
      .map(
        (t, j) =>
          `<div class="kwbox"><strong>${esc(t)}<span class="kwcount"></span></strong>${bins[j].join("") || '<div class="empty">沒有單獨命中的檔名</div>'}</div>`,
      )
      .join("");
    const ambiguous = amb.length
      ? `<div class="kwbox" style="margin-top:12px"><strong class="ambig">符合多組，請選擇<span>${amb.length} 針</span></strong>${amb.join("")}</div>`
      : "";
    const unmatched = other.length
      ? `<details><summary>未命中 · ${other.length} 針</summary>${files(other)}</details>`
      : "";
    view.innerHTML = `<div class="kwlist">${cards}</div>${ambiguous}${unmatched}`;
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
    $("kwNote").textContent = !$("query").value.trim()
      ? "比對檔名，不分大小寫"
      : `${proposal.size} 針 · ${groups.size} 組` +
        (added ? `　新勾選 ${added} 針` : "") +
        (changed ? `　改組 ${changed} 針` : "");
    $("applyKw").disabled = !proposal.size;
    $("applyKw").textContent = added ? "勾選並分組" : "套用分組";
    for (const el of $("matches").querySelectorAll(".kwcount")) {
      const card = el.closest(".kwbox"),
        n = card.querySelectorAll("input:checked").length,
        all = card.querySelectorAll("input").length;
      el.textContent = (n < all ? n + "/" : "") + all + " 針";
    }
  }
  $("keywords").onclick = () => {
    $("query").value = $("filter").value;
    keywords(true);
  };
  $("query").oninput = suggest;
  $("cancelKw").onclick = () => {
    keywords(false);
    $("filter").focus();
  };
  $("kw").onchange = suggest;
  $("matches").onchange = (e) => {
    const el = e.target;
    if (!el.hasAttribute("data-i")) return;
    const i = +el.dataset.i;
    if (el.matches("input")) {
      if (el.checked) skipped.delete(i);
      else skipped.add(i);
    }
    if (el.value && (el.checked || el.matches("select")))
      proposal.set(i, el.value);
    else proposal.delete(i);
    totals();
  };
  $("applyKw").onclick = () => {
    if (!proposal.size) return;
    keywords(false);
    $("filter").value = "";
    onApply(proposal);
  };

  return () => keywords(false);
}
