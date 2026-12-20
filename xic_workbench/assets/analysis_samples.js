import { createSampleEditor } from "./analysis_sample_editor.js";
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
    notes.push(`未開啟已排除的 RAW：${summary.unopened_context.join("、")}`);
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

let editor;
export function renderSampleActions() {
  if ($("sample-editor")?.open) editor.setBusy(isBusy());
}

export function bindSamples() {
  const dialog = $("sample-editor");
  editor = createSampleEditor({ roleLabels, lock });
  const load = () =>
    editor.load(
      sampleMetadata.forPage(editing),
      editing,
      state.config.analyzed_roles[editing],
    );
  sampleMetadata.subscribe(({ pages, replaced }) => {
    for (const page of pages) {
      renderConflicts(page);
      renderRoleSummary(page);
    }
    if (replaced && pages.includes(editing) && dialog.open && !editor.dirty)
      load();
    lock();
  });
  $("sample-done").onclick = () =>
    act(async () => {
      if (isBusy()) return;
      const edits = editor.patches();
      if (
        Object.keys(edits).length ||
        sampleMetadata.forPage(editing).source === "raw"
      )
        await sampleMetadata.edit(editing, edits);
      dialog.close();
    });
  for (const [page, spec] of Object.entries(samplePages)) {
    $(sampleId(page, "samples-edit")).onclick = () =>
      act(async () => {
        const listing = await sampleMetadata.refreshEditor(page);
        if (state.view !== page || listing === "stale") return;
        if (
          listing === "relist" ||
          ($(spec.dll).value.trim() &&
            sampleMetadata.forPage(page).summary?.chronology_pending)
        )
          await listSamples(page);
        if (state.view !== page || dialog.open) return;
        editing = page;
        $("sample-import").dataset.browse = spec.sequence;
        load();
        dialog.showModal();
        lock();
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
  $("sample-export").onclick = () =>
    act(async () => {
      const page = editing;
      const path = await requestPath(
        "匯出樣本表 TSV / CSV",
        `${$(samplePages[page].output).value.replace(/[\\/]+$/, "")}\\sample_metadata.tsv`,
      );
      if (path) {
        await api("/api/samples/export", {
          samples: editor.exportRows,
          path,
        });
        done(`樣本資料已匯出：${path}`);
      }
    });
}
