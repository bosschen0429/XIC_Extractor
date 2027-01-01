import { createSampleEditor } from "./analysis_sample_editor.js";
import { createSampleMetadata } from "./analysis_sample_metadata.js";
import { analysis, state } from "./analysis_state.js";
import {
  $,
  act,
  api,
  bindAction,
  done,
  button,
  el,
  isBusy,
  lock,
  pickPath,
  ui,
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
  },
  untargeted: {
    prefix: "",
    sequence: "sequence-source",
    rawDir: "u-raw_dir",
    dll: "u-dll_dir",
    output: "u-output_dir",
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
const NAMES_SHOWN = 5;
function nameList(names) {
  const shown = names.slice(0, NAMES_SHOWN).join("、");
  return names.length > NAMES_SHOWN ? `${shown} 等` : shown;
}
function folderNotes({ added, removed }) {
  return [
    ["新增", added],
    ["移走", removed],
  ]
    .filter(([, names]) => names.length)
    .map(([change, names]) => {
      const note = el("li", `${change} ${names.length} 針：${nameList(names)}`);
      note.dataset.hint = names.join("、");
      return note;
    });
}
function summaryNotes(summary) {
  const notes = [];
  const confirmed = summary.annotation_source === "confirmed";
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
      `${confirmed ? "資料夾裡找不到" : "未配對的上機資訊"}：${summary.unmatched_sequence_names.join("、")}`,
    );
  if (summary.ambiguous_sequence_names?.length)
    notes.push(
      `需確認的重複／歧義配對：${summary.ambiguous_sequence_names.join("、")}`,
    );
  if (
    !confirmed &&
    summary.sequence_source &&
    summary.unmatched_raw_stems?.length
  )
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
  const changes = sampleMetadata.folderChanges(page);
  const changed = changes.added.length + changes.removed.length > 0;
  const run = page === "targeted" && !changed ? runOfChosenBatch() : null;
  const complete =
    listed &&
    !listed.chronology_pending &&
    (listed.sequence_source || !run?.input_paths.sequence_source);
  const summary = complete ? listed : run?.sample_summary || listed;
  const notes = [
    ...folderNotes(changes),
    ...(summary ? summaryNotes(summary).map((note) => el("li", note)) : []),
  ];
  const list = $(sampleId(page, "samples-conflicts"));
  list.replaceChildren(...notes);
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
  }
}
function renderSequenceLine(page) {
  const path = $(samplePages[page].sequence).value.trim();
  $(sampleId(page, "sequence-name")).textContent = path.split(/[\\/]/).pop();
  $(sampleId(page, "sequence-label")).hidden = !path;
  $(sampleId(page, "sequence-name")).dataset.hint = path;
  if (editing === page) {
    $("sample-remove").hidden = !path;
    $("sample-import-label").textContent = path ? "更換上機資訊" : "匯入上機資訊";
  }
}
export function groupChip(tag, { group, count, color }) {
  const chip = el(tag, undefined, "group-chip");
  const swatch = el("span", undefined, "group-swatch");
  if (color) swatch.style.setProperty("--group-color", color);
  const name = el("span", undefined, "group-name");
  window.XicInspector.wrapLabel(name, group);
  chip.append(swatch, name, " ", el("span", String(count), "group-count"));
  return chip;
}
function roleSummary(page, rows) {
  const counts = new Map();
  for (const sample of rows.filter((row) => !row.excluded))
    counts.set(sample.sample_role, (counts.get(sample.sample_role) || 0) + 1);
  const analyzed = new Set(state.config.analyzed_roles[page]);
  const counted = (used) =>
    roles
      .filter((role) => counts.has(role) && analyzed.has(role) === used)
      .map((role) => {
        const label = role === "sample" ? "樣本" : " " + roleLabels[role];
        return el("span", `${counts.get(role)} 個${label}`, "role-count");
      });
  const used = counted(true);
  const skipped = counted(false);
  const excluded = rows.filter((row) => row.excluded);
  const labelled = skipped.length > 0;
  if (excluded.length) {
    const names = excluded.map((row) => row.raw_stem);
    const item = el("span", `排除 ${names.length}（${nameList(names)}）`);
    item.dataset.hint = names.join("、");
    skipped.push(item);
  }
  if (!labelled) return [...used, ...skipped];
  const group = (label, items) => {
    const node = el("span", undefined, "role-counts");
    node.append(...spaced([el("span", label), ...items]));
    return node;
  };
  return [
    group("分析", used.length ? used : [el("span", "無")]),
    group("不分析", skipped),
  ];
}
const spaced = (nodes) => nodes.flatMap((node) => [node, " "]);
function folderStatus(page) {
  const { kind, message } = sampleMetadata.folderState(page);
  if (kind === "reading")
    return [el("span", undefined, "spinner"), el("span", "讀取樣本中")];
  if (kind === "failed")
    return [
      el("span", message ? `讀不到樣本：${message}` : "樣本讀取已停止", "warn-text"),
      button("重新讀取", () => listSamples(page).catch(() => {}), "text-button"),
    ];
  if (kind === "empty") return [el("span", "資料夾內沒有 RAW 檔，請選擇其他資料夾", "warn-text")];
  return $(samplePages[page].rawDir).value.trim()
    ? []
    : [el("span", "選擇 RAW 資料夾後自動列出")];
}
export function renderRoleSummary(page) {
  const set = sampleMetadata.forPage(page);
  const summary = $(sampleId(page, "role-summary"));
  summary.toggleAttribute("data-empty", !set.rows.length);
  summary.replaceChildren(
    ...spaced(set.rows.length ? roleSummary(page, set.rows) : folderStatus(page)),
  );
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
function usableFolders() {
  const folders = Object.values(samplePages).map((spec) => $(spec.rawDir));
  return new Set(
    folders.map((input) => input.dataset.validatedPath).filter(Boolean),
  );
}
export function relistUsableFolders() {
  const usable = usableFolders();
  listChosenFolders((rawDir) => usable.has(rawDir));
}
export function listChosenFolders(include = Boolean) {
  const listed = new Set();
  for (const [page, spec] of Object.entries(samplePages)) {
    if (!include($(spec.rawDir).value.trim())) continue;
    const key = [spec.rawDir, spec.sequence, spec.dll]
      .map((id) => $(id).value)
      .join("|");
    if (listed.has(key)) continue;
    listed.add(key);
    sampleMetadata
      .preview(page, undefined, Boolean($(spec.dll).value))
      .catch(() => {});
  }
}
export async function refreshFolder(page) {
  if (await sampleMetadata.refreshFolder(page).catch(() => false))
    listSamples(page).catch(() => {});
}
async function refreshOnReturn() {
  const page = state.view;
  const spec = samplePages[page];
  if (!spec || isBusy() || document.querySelector("dialog[open]")) return;
  if (!usableFolders().has($(spec.rawDir).value.trim())) return;
  await refreshFolder(page);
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
  window.addEventListener("focus", refreshOnReturn);
  const dialog = $("sample-editor");
  editor = createSampleEditor({ roleLabels, lock, palette: state.config.group_palette });
  let pendingClose;
  async function closeEditor() {
    if (pendingClose) await pendingClose;
    if (!dialog.open) return;
    if (!editor.dirty) return dialog.close();
    pendingClose = ui.confirm({
      title: "捨棄樣本修改？",
      message: "關閉後，這次尚未儲存的勾選、角色與組別修改都會捨棄。",
      accept: "捨棄修改",
      cancel: "繼續編輯",
      danger: true,
    });
    if (await pendingClose) dialog.close();
    pendingClose = null;
  }
  $("sample-cancel").onclick = $("sample-close").onclick = closeEditor;
  $("sample-reset").onclick = async () => {
    $("sample-more").hidePopover();
    if (await ui.confirm({
      title: "重設全部修改？",
      message: "勾選、角色和組別將回到開啟時的設定。",
      accept: "重設全部修改",
      cancel: "繼續編輯",
      danger: true,
    })) editor.reset();
  };
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeEditor();
  });
  const load = () =>
    editor.load(
      sampleMetadata.forPage(editing),
      editing,
      state.config.analyzed_roles[editing],
      $(samplePages[editing].rawDir).value.trim(),
      sampleMetadata.folderChanges(editing).added,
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
  dialog.addEventListener("close", () => {
    $(sampleId(editing, "role-summary")).parentElement.append($(sampleId(editing, "samples-feedback")));
  });
  $("sample-remove").onclick = () => {
    const field = $(samplePages[editing].sequence);
    field.value = "";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const problem = $("sample-save-error");
  bindAction($("sample-done"), async () => {
    if (isBusy()) return;
    const edits = editor.patches();
    const changed = Object.keys(edits).length ||
      sampleMetadata.folderChanges(editing).added.length ||
      sampleMetadata.forPage(editing).source === "raw";
    if (changed) {
      problem.hidden = true;
      try {
        await sampleMetadata.edit(editing, edits);
      } catch (error) {
        if (!dialog.open) throw new Error(`樣本儲存失敗。 ${error.message}`);
        problem.textContent = `樣本儲存失敗。 ${error.message} 修改仍在，請再按「儲存樣本」。`;
        problem.hidden = false;
        $("sample-done").focus();
        return;
      }
    }
    dialog.close();
    if (changed) done("樣本設定已儲存。");
  });
  for (const [page, spec] of Object.entries(samplePages)) {
    $(sampleId(page, "samples-edit")).onclick = () =>
      act(async () => {
        let errorMessage = "";
        try {
          const listing = await sampleMetadata.refreshEditor(page);
          if (state.view !== page || listing === "stale") return;
          if (
            listing === "relist" ||
            ($(spec.dll).value.trim() &&
              sampleMetadata.forPage(page).summary?.chronology_pending)
          )
            await listSamples(page);
        } catch (error) {
          if (!$(spec.sequence).value) throw error;
          errorMessage = error.message;
        }
        if (!$(sampleId(page, "samples-edit")).checkVisibility() || dialog.open) return;
        editing = page;
        problem.hidden = !errorMessage;
        problem.textContent = errorMessage;
        $("sample-import").dataset.browse = spec.sequence;
        renderSequenceLine(page);
        $("sample-content").before($(sampleId(page, "samples-feedback")));
        load();
        editor.show();
        lock();
      });
    $(spec.sequence).addEventListener("input", () => {
      if (editing === page) problem.hidden = true;
      sampleMetadata.clear(page);
      renderSequenceLine(page);
    });
    $(spec.sequence).addEventListener("change", () =>
      act(() => listSamples(page, Boolean($(spec.sequence).value.trim()))),
    );
  }
  bindAction($("sample-export"), async () => {
    const page = editing;
    const path = await pickPath(
      "save-samples",
      `${$(samplePages[page].output).value.replace(/[\\/]+$/, "")}\\sample_metadata.xlsx`,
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
