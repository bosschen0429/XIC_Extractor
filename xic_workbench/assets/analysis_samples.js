import { createRowSelection } from "./analysis_row_selection.js";
import { createSampleMetadata } from "./analysis_sample_metadata.js";
import { analysis, state } from "./analysis_state.js";
import {
  $,
  act,
  api,
  done,
  el,
  isBusy,
  lock,
  requestPath,
} from "./analysis_ui.js";

let editing = "untargeted";
const roles = ["sample", "qc", "std", "blank", "other"];
const roleLabels = {
  sample: "Sample",
  qc: "QC",
  std: "STD",
  blank: "Blank",
  other: "Other",
};
export const samplePages = {
  targeted: {
    prefix: "t-",
    sequence: "t-injection_order_source",
    rawDir: "t-data_dir",
    dll: "t-dll_dir",
    output: "t-output_dir",
    step: 3,
  },
  untargeted: {
    prefix: "",
    sequence: "sequence-source",
    rawDir: "u-raw_dir",
    dll: "u-dll_dir",
    output: "u-output_dir",
    step: 3,
  },
};
export const sampleMetadata = createSampleMetadata({
  request: api,
  jobBusy: () => Boolean(analysis?.snapshot.busy),
  inputs: (page) => {
    const spec = samplePages[page];
    return {
      raw_dir: $(spec.rawDir).value,
      dll_dir: $(spec.dll).value,
      sequence_source: $(spec.sequence).value,
    };
  },
});
export const sampleId = (page, part) => `${samplePages[page].prefix}${part}`;
function summaryNotes(summary) {
  const notes = [];
  for (const conflict of summary.conflicts || []) {
    const names = conflict.sequence_names.join("、");
    if (conflict.kind === "duplicate_order")
      notes.push(
        `序號 ${conflict.detail} 出現 ${conflict.sequence_names.length} 次：${names}`,
      );
    else {
      const [file, text] = conflict.detail.split(" / ");
      notes.push(`${names}：檔名是 ${file}，描述寫 ${text}`);
    }
  }
  if (summary.unreadable_raw?.length)
    notes.push(
      `讀不到檔頭（分析前會停止）：${summary.unreadable_raw.join("、")}`,
    );
  if (summary.unopened_context?.length)
    notes.push(
      `未開啟已排除的 RAW：${summary.unopened_context.join("、")}`,
    );
  if (summary.unmatched_sequence_names?.length)
    notes.push(
      `未配對的上機資訊：${summary.unmatched_sequence_names.join("、")}`,
    );
  if (summary.ambiguous_sequence_names?.length)
    notes.push(
      `需確認的重複／歧義配對：${summary.ambiguous_sequence_names.join("、")}`,
    );
  if (summary.sequence_source && summary.unmatched_raw_stems?.length)
    notes.push(
      `尚無上機資訊配對的 RAW：${summary.unmatched_raw_stems.join("、")}`,
    );
  return notes;
}
function runOfChosenBatch() {
  if (!analysis) return null;
  const { job, results } = analysis.snapshot;
  const run = job?.kind === "targeted" ? job : results.targeted;
  if (run?.input_paths?.raw_dir !== $("t-data_dir").value) return null;
  const sequence = $("t-injection_order_source").value;
  const reloaded = !sequence && !state.dirty.targeted;
  return reloaded || run.input_paths.sequence_source === sequence ? run : null;
}
export function renderConflicts(page) {
  const listed = sampleMetadata.forPage(page).summary;
  const run = page === "targeted" ? runOfChosenBatch() : null;
  const complete =
    listed &&
    !listed.chronology_pending &&
    (listed.sequence_source || !run?.input_paths.sequence_source);
  const summary = complete ? listed : run?.sample_summary || listed;
  const notes = summary ? summaryNotes(summary) : [];
  const list = $(sampleId(page, "samples-conflicts"));
  list.replaceChildren(...notes.map((note) => el("li", note)));
  list.hidden = !notes.length;
}
export function mountSampleSteps() {
  for (const [page, spec] of Object.entries(samplePages)) {
    const section = document.querySelector(`[data-sample-step="${page}"]`);
    section.replaceChildren($("sample-step-template").content.cloneNode(true));
    for (const node of section.querySelectorAll("[data-part]"))
      node.id =
        node.dataset.part === "sequence-source"
          ? spec.sequence
          : sampleId(page, node.dataset.part);
    $(sampleId(page, "step-no")).textContent = spec.step;
    $(sampleId(page, "sequence-browse")).dataset.browse = spec.sequence;
  }
}
function renderSequenceLine(page) {
  const path = $(samplePages[page].sequence).value.trim();
  $(sampleId(page, "sequence-name")).textContent = path
    ? path.split(/[\\/]/).pop()
    : "未使用";
  $(sampleId(page, "sequence-name")).title = path;
  $(sampleId(page, "sequence-remove")).hidden = !path;
  $(sampleId(page, "sequence-browse")).textContent = path ? "更換" : "選擇";
}
function groupChip(tag, { group, count, color }) {
  const chip = el(tag, undefined, "group-chip");
  const swatch = el("span", undefined, "group-swatch");
  if (color) swatch.style.background = color;
  chip.append(swatch, `${group} `, el("span", String(count), "group-count"));
  return chip;
}
function roleSummary(page, rows) {
  const counts = new Map();
  for (const sample of rows.filter((row) => !row.excluded))
    counts.set(sample.sample_role, (counts.get(sample.sample_role) || 0) + 1);
  const analyzed = new Set(state.config.analyzed_roles[page]);
  const counted = (keep) =>
    roles
      .filter((role) => counts.has(role) && keep(analyzed.has(role)))
      .map((role) => `${roleLabels[role]} ${counts.get(role)}`);
  const used = counted((yes) => yes);
  const skipped = counted((yes) => !yes);
  const excluded = rows.filter((row) => row.excluded).length;
  if (!skipped.length)
    return [...used, ...(excluded ? [`排除 ${excluded}`] : [])].join(" · ");
  if (excluded) skipped.push(`排除 ${excluded}`);
  return `分析：${used.join(" · ") || "無"}；不分析：${skipped.join(" · ")}`;
}
export function renderRoleSummary(page) {
  const set = sampleMetadata.forPage(page);
  $(sampleId(page, "role-summary")).textContent = set.rows.length
    ? roleSummary(page, set.rows)
    : "尚未讀取樣本";
  const groups = set.rows.length ? set.overview?.groups || [] : [];
  const line = $(sampleId(page, "group-summary"));
  line.replaceChildren(...groups.map((group) => groupChip("span", group)));
  line.hidden = !groups.length;
  renderSequenceLine(page);
}

let pendingListing = null;
export async function listSamples(page, importSequence = false) {
  const spec = samplePages[page];
  if (!$(spec.rawDir).value.trim()) return;
  if (!importSequence) {
    sampleMetadata.interrupt(page);
    if ($(spec.dll).value.trim()) await sampleMetadata.readHeaders(page);
    else await sampleMetadata.preview(page);
    return;
  }
  if (isBusy()) {
    if (analysis?.snapshot.job?.kind === "samples") {
      pendingListing = {
        page,
        importSequence:
          importSequence ||
          (pendingListing?.page === page && pendingListing.importSequence),
      };
      return;
    }
    await sampleMetadata.preview(page);
    return;
  }
  await analysis.start("samples", {
    page,
    raw_dir: $(spec.rawDir).value,
    dll_dir: $(spec.dll).value,
    sequence_source: $(spec.sequence).value,
    import_sequence: importSequence,
  });
}
export function resumeSampleListing(stopped) {
  const pending = pendingListing;
  pendingListing = null;
  if (pending && !stopped)
    act(() => listSamples(pending.page, pending.importSequence));
}
let unmatched = null;
const selection = createRowSelection({
  box: () => $("sample-table"),
  rowSelector: "tr[data-stem]",
  keyOf: (tr) => tr.dataset.stem,
  order: () => visibleRows().map((row) => row.raw_stem),
  onChange: () => renderSelection(),
});
const byRawName = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
function visibleRows() {
  const filter = $("sample-filter").value.trim().toLowerCase();
  return sampleMetadata
    .forPage(editing)
    .rows.filter(
      (row) =>
        !filter ||
        [row.raw_stem, row.sample_name].join(" ").toLowerCase().includes(filter),
    )
    .sort(
      (a, b) =>
        Number(Boolean(a.excluded)) - Number(Boolean(b.excluded)) ||
        byRawName.compare(a.raw_stem, b.raw_stem),
    );
}
function clearSelection() {
  selection.clear();
  unmatched = null;
}
export function renderSampleActions() {
  if ($("sample-editor")?.open) renderSelection();
}
const groupKey = (group) =>
  (group || "").trim().split(/\s+/).join(" ").toLowerCase().replace(/^other$/, "");
const isStudy = (row) => row.sample_role === "sample" && !row.excluded;
function renderSelection() {
  const count = selection.keys.size;
  const rows = sampleMetadata
    .forPage(editing)
    .rows.filter((row) => selection.keys.has(row.raw_stem));
  const disabled = !sampleMetadata.canEdit;
  $("sample-actions").classList.toggle("reserved", !count);
  $("sample-file-actions").classList.toggle("reserved", Boolean(count));
  const leftover =
    unmatched?.size === count && [...unmatched].every((key) => selection.keys.has(key));
  $("sample-selection").textContent = `${leftover ? "未對到關鍵字" : "已選"} ${count}`;
  for (const node of $("sample-actions").querySelectorAll("button"))
    node.disabled = disabled;
  $("sample-group-by-keyword").disabled = disabled;
  $("sample-exclude").textContent =
    rows.length && rows.every((row) => row.excluded) ? "取消排除" : "排除";
  for (const tr of $("sample-rows").querySelectorAll("tr[data-stem]"))
    tr.classList.toggle("selected", selection.keys.has(tr.dataset.stem));
}
function renderSamples() {
  const set = sampleMetadata.forPage(editing);
  const rows = visibleRows();
  const known = new Set(set.rows.map((row) => row.raw_stem));
  selection.retain(known);
  $("sample-rows").replaceChildren(
    ...rows.map((row) => {
      const tr = el("tr");
      tr.dataset.stem = row.raw_stem;
      tr.classList.toggle("excluded", Boolean(row.excluded));
      tr.classList.toggle("other", row.sample_role === "other");
      tr.append(
        el("td", row.raw_stem, "mono"),
        el("td", row.sample_name || row.raw_stem),
        el("td", roleLabels[row.sample_role] || row.sample_role),
        el("td", row.group || ""),
      );
      for (const td of tr.cells) td.title = td.textContent;
      return tr;
    }),
  );
  renderGroupChips(set);
  $("sample-group-options").replaceChildren(
    ...[...new Set(set.rows.map((row) => row.group).filter(Boolean))].map(
      (group) => Object.assign(el("option"), { value: group }),
    ),
  );
  if (!set.rows.length) {
    const tr = el("tr", undefined, "sample-empty");
    const td = el("td", "選好 RAW 資料夾後列出樣本。");
    td.colSpan = 4;
    tr.append(td);
    $("sample-rows").append(tr);
  }
  $("sample-editor-count").textContent =
    rows.length === set.rows.length
      ? `共 ${set.rows.length} 個樣本`
      : `顯示 ${rows.length} ／ 共 ${set.rows.length} 個樣本`;
  renderSelection();
  lock();
}
function renderGroupChips(set) {
  const overview = set.rows.length ? set.overview : null;
  const chips = (overview?.groups || []).map((group) => {
    const chip = groupChip("button", group);
    chip.onclick = () =>
      selectRows((row) => !row.excluded && groupKey(row.group) === groupKey(group.group));
    return chip;
  });
  if (overview?.ungrouped) {
    const chip = groupChip("button", { group: "未分組", count: overview.ungrouped });
    chip.classList.add("ungrouped");
    chip.onclick = () => selectRows((row) => isStudy(row) && !groupKey(row.group));
    chips.push(chip);
  }
  for (const chip of chips) chip.type = "button";
  $("sample-groups").replaceChildren(...chips);
  $("sample-groups").hidden = !chips.length;
}
function selectRows(match) {
  $("sample-filter").value = "";
  unmatched = null;
  selection.keys = new Set(
    sampleMetadata
      .forPage(editing)
      .rows.filter(match)
      .map((row) => row.raw_stem),
  );
  renderSamples();
  $("sample-rows").querySelector("tr.selected")?.scrollIntoView({ block: "nearest" });
}
function assignGroups(groups) {
  if (!sampleMetadata.canEdit) return;
  $("sample-filter").value = "";
  act(() =>
    Promise.all(
      groups.map(([group, stems]) => sampleMetadata.edit(editing, stems, { group })),
    ),
  );
}
function apply(change) {
  const stems = [...selection.keys];
  if (!stems.length || !sampleMetadata.canEdit) return;
  clearSelection();
  act(() => sampleMetadata.edit(editing, stems, change));
  renderSamples();
}
function groupByKeyword() {
  const names = [
    ...new Set(
      $("sample-keywords")
        .value.split(/[,，、]/)
        .map((name) => name.trim())
        .filter(Boolean),
    ),
  ];
  if (!names.length || !sampleMetadata.canEdit) return;
  const assigned = new Map(names.map((name) => [name, []]));
  const left = [];
  for (const row of sampleMetadata.forPage(editing).rows.filter(isStudy)) {
    const text = `${row.raw_stem} ${row.sample_name || ""}`.toLowerCase();
    const hits = names.filter((name) => text.includes(name.toLowerCase()));
    if (hits.length === 1) assigned.get(hits[0]).push(row.raw_stem);
    else left.push(row.raw_stem);
  }
  assignGroups([...assigned].filter(([, stems]) => stems.length));
  selection.keys = new Set(left);
  unmatched = new Set(left);
  $("sample-keywords").value = "";
  renderSamples();
}
function toggleExclusion() {
  const rows = sampleMetadata
    .forPage(editing)
    .rows.filter((row) => selection.keys.has(row.raw_stem));
  apply({ excluded: !rows.every((row) => row.excluded) });
}

export function bindSamples() {
  sampleMetadata.subscribe(({ pages, replaced }) => {
    for (const page of pages) {
      renderConflicts(page);
      renderRoleSummary(page);
    }
    if (pages.includes(editing) && $("sample-editor").open) {
      if (replaced) renderSamples();
      else renderSelection();
    }
    lock();
  });
  for (const [page, spec] of Object.entries(samplePages)) {
    $(sampleId(page, "samples-edit")).onclick = () =>
      act(async () => {
        const listing = await sampleMetadata.refreshEditor(page);
        if (state.view !== page || listing === "stale") return;
        editing = page;
        clearSelection();
        $("sample-filter").value = "";
        $("sample-import").dataset.browse = spec.sequence;
        renderSamples();
        $("sample-editor").showModal();
        if (listing === "relist") await listSamples(page);
      });
    $(sampleId(page, "sequence-remove")).onclick = () => {
      const field = $(spec.sequence);
      field.value = "";
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.dispatchEvent(new Event("change", { bubbles: true }));
    };
    $(spec.sequence).addEventListener("input", () => {
      sampleMetadata.clear(page);
      renderSequenceLine(page);
    });
    $(spec.sequence).addEventListener("change", () =>
      act(() => listSamples(page, Boolean($(spec.sequence).value.trim()))),
    );
  }
  for (const [index, role] of roles.entries()) {
    const node = el("button", roleLabels[role]);
    node.type = "button";
    const key = el("kbd", String(index + 1));
    key.setAttribute("aria-hidden", "true");
    node.prepend(key, " ");
    node.onclick = () => apply({ sample_role: role });
    $("sample-roles").append(node);
  }
  $("sample-apply-group").onclick = () => {
    const group = $("sample-group").value.trim();
    if (group) apply({ group });
  };
  $("sample-clear-group").onclick = () => apply({ group: "" });
  $("sample-group-by-keyword").onclick = groupByKeyword;
  for (const [input, button] of [
    ["sample-group", "sample-apply-group"],
    ["sample-keywords", "sample-group-by-keyword"],
  ])
    $(input).addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      $(button).click();
    });
  $("sample-exclude").onclick = toggleExclusion;
  $("sample-filter").oninput = () => {
    clearSelection();
    if ($("sample-filter").value.trim())
      selection.keys = new Set(visibleRows().map((row) => row.raw_stem));
    renderSamples();
  };
  selection.bind($("sample-rows"));
  $("sample-editor").addEventListener("keydown", (event) => {
    if (event.target.closest("input, select, textarea")) return;
    const role = roles[Number(event.key) - 1];
    if (/^[1-5]$/.test(event.key) && selection.keys.size && role) {
      event.preventDefault();
      apply({ sample_role: role });
    }
  });
  $("sample-export").onclick = () =>
    act(async () => {
      const page = editing;
      const path = await requestPath(
        "匯出樣本表 TSV / CSV",
        `${$(samplePages[page].output).value.replace(/[\\/]+$/, "")}\\sample_metadata.tsv`,
      );
      if (path) {
        await api("/api/samples/export", {
          samples: sampleMetadata.forPage(page).rows,
          path,
        });
        done(`樣本資料已匯出：${path}`);
      }
    });
}
