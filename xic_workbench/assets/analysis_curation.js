import { createCurationSession } from "./analysis_curation_session.js";
import { showResult } from "./analysis_setup.js";
import { analysis, state, updateConfig } from "./analysis_state.js";
import {
  curationPreviewed,
  curationPreviewSettled,
  folderKey,
  showBatchOverview,
} from "./workspace.js";
import {
  $,
  act,
  bindJobButton,
  api,
  el,
  lock,
  pathField,
  pathTail,
  ui,
} from "./analysis_ui.js";

export let curation = null;
let sampleLine = null;
const SAMPLE_STEP = "group_presence";
const shownReason = (step, detection) =>
  detection.sample_source || step.key !== SAMPLE_STEP
    ? step.unavailable_reason
    : "";

export function loadCurationSource(sourceDir) {
  $("curation-source_dir").value = sourceDir;
  $("curation-sample_metadata").value = "";
  $("curation-istd").value = "";
  $("curation-nucleosides").value = "";
  curation.load(sourceDir);
}
export function showCurationResult() {
  const curated = analysis.snapshot.results.curation;
  $("curation-result").hidden =
    !curated ||
    folderKey(curated.source_dir) !==
      folderKey(curation.snapshot.sources.source_dir);
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
}
export function openCuration(sourceDir) {
  showResult();
  showBatchOverview();
  $("result-curation").hidden = false;
  $("result-curation").open = true;
  $("result-curation").scrollIntoView({ behavior: "smooth" });
  return loadCurationSource(sourceDir);
}
export function prepareResult(page) {
  const panel = $("result-curation");
  const load = () => {
    const folder = page.source.replace(/[\\/][^\\/]+$/, "");
    if (curation.snapshot.runSource !== folder)
      act(() => loadCurationSource(folder));
    else curation.setSources(curation.snapshot.sources, { refresh: true });
  };
  panel.hidden = page.overview?.kind !== "untargeted";
  panel.open = Boolean(page.curatable);
  panel.ontoggle = () => panel.open && load();
  if (page.curatable) load();
}
function renderSources(list, detection, error) {
  list.replaceChildren();
  const item = (tone, label, detail) => {
    const line = el("li", undefined, tone);
    const body = el("div", undefined, "check-item");
    body.title = detail;
    body.append(
      ui.icon(tone === "ok" ? "check-circle" : "dot"),
      el("strong", label),
      el("small", detail, "mono"),
    );
    line.append(body);
    list.append(line);
    return line;
  };
  $("curation-source_dir-row").after(sampleLine);
  if (error) item("todo", "Alignment 輸出", error);
  else if (detection) {
    const source = detection.sample_source;
    const samples = item(
      source ? "ok" : "info",
      "樣本資料",
      !source
        ? "未找到；依組別檢出率篩選無法使用"
        : {
            file: `選擇的檔案 ${pathTail(source.label)}`,
            run: `${source.label}（${detection.sample_count} 個樣本，${detection.study_sample_count} 個未排除研究樣本）`,
            confirmed: "RAW 資料夾已確認的樣本資訊",
          }[source.kind],
    );
    if (!source) samples.append(sampleLine);
    const istd = detection.istd_source;
    item(
      istd ? "ok" : "todo",
      "ISTD 清單",
      !istd
        ? "本次未宣告 ISTD；有使用請在「改用其他來源」補入"
        : `${istd.kind === "file" ? `選擇的檔案 ${pathTail(istd.label)}` : istd.label}（${detection.istd_count} 個 ISTD，一律保留）`,
    );
  }
}
function renderCuration(snapshot) {
  const { detection, sourceError: error } = snapshot;
  const list = $("curation-source");
  if (detection || error || !list.contains(sampleLine))
    renderSources(list, detection, error);
  $("curation-source-step").classList.toggle(
    "carried",
    Boolean(
      detection &&
        !error &&
        detection.sample_source?.kind === "run" &&
        detection.istd_source &&
        snapshot.sources.source_dir === snapshot.runSource,
    ),
  );
  $("curation-output").textContent = detection
    ? `新資料夾：${detection.output_dir.replace(/_\d{8}_\d{6}$/, "_<開始時間>")}`
    : "選擇 Alignment 輸出後顯示";
  const container = $("curation-steps");
  container.replaceChildren();
  if (!detection) {
    const note = el("p", undefined, error ? "result-warning" : "subtle");
    if (error) note.append(ui.icon("alert"));
    note.append(error || "選擇 Untargeted 結果資料夾後列出整理步驟。");
    container.append(note);
    return;
  }
  for (const [index, step] of detection.steps.entries()) {
    const remembered = snapshot.settings[step.key];
    const unavailable = Boolean(step.unavailable_reason);
    const reason = shownReason(step, detection);
    const block = el("div", undefined, "curation-step");
    block.dataset.step = step.key;
    const toggle = el("label", undefined, "field checkbox");
    const input = el("input");
    input.type = "checkbox";
    input.id = `curation-step-${step.key}`;
    if (unavailable) input.disabled = true;
    else {
      input.dataset.analysisIdle = "";
      input.checked = remembered.enabled;
    }
    toggle.append(input, el("span", `${index + 1}. ${step.label}`));
    toggle.title = step.description;
    block.append(toggle);
    if (step.list_label) block.append(el("small", step.list_label, "subtle"));
    if (step.presets?.length) {
      const field = el("label", undefined, "field");
      const select = el("select");
      select.id = `curation-${step.key}-preset`;
      for (const preset of step.presets) {
        const option = el("option", `${preset.label}：${preset.description}`);
        option.value = preset.key;
        select.append(option);
      }
      select.value = remembered.preset;
      if (unavailable) select.disabled = true;
      else select.dataset.analysisIdle = "";
      field.append(el("span", "Preset"), select);
      block.append(field);
    }
    if (step.groups && Object.keys(step.groups).length)
      block.append(el("small", `組別（未排除研究樣本）：${groupCounts(step.groups)}`, "subtle"));
    for (const parameter of step.parameters) {
      const switched = parameter.kind === "switch";
      const field = el("label", undefined, switched ? "field checkbox" : "field");
      const value = el("input");
      value.id = `curation-${step.key}-${parameter.key}`;
      value.title = parameter.help;
      if (switched) {
        value.type = "checkbox";
        value.checked = remembered.parameters[parameter.key];
      } else {
        value.type = "number";
        value.step = "any";
        value.min = parameter.minimum;
        value.max = parameter.maximum;
        value.placeholder = `${parameter.minimum}–${parameter.maximum}`;
        value.value = remembered.parameters[parameter.key];
      }
      if (unavailable) value.disabled = true;
      else value.dataset.analysisIdle = "";
      field.append(...(switched ? [value, el("span", parameter.label)] : [el("span", parameter.label), value]));
      block.append(field);
    }
    if (reason) {
      const warning = el("p", undefined, "result-warning");
      warning.append(ui.icon("alert"), `目前無法使用：${reason}`);
      block.append(warning);
    }
    container.append(block);
  }
}
const groupCounts = (groups) =>
  Object.entries(groups).map(([name, count]) => `${name} ${count}`).join("、");
export function removalCauses(step) {
  if (!step.causes?.length) return [];
  const list = el("ul", undefined, "removal-causes");
  for (const cause of step.causes)
    list.append(el("li", `${cause.label}：${cause.count} 列`));
  return [el("p", `${step.label}移除的 ${step.removed} 列，依原因：`), list];
}
function renderPreview(snapshot) {
  const host = $("curation-preview");
  const preview = snapshot.preview;
  if (!preview) {
    host.textContent = snapshot.message;
    return;
  }
  host.replaceChildren(
    el(
      "p",
      `原始 ${preview.feature_count} 列 → 保留 ${preview.kept} 列、移除 ${preview.removed} 列。`,
    ),
  );
  host.append(
    el(
      "p",
      preview.istd_count
        ? `本次 ${preview.istd_count} 個 ISTD，保護 ${preview.protected} 列。`
        : "本次沒有 ISTD 保護。",
    ),
  );
  const table = el("table");
  const head = el("tr");
  for (const name of ["步驟", "輸入", "保留", "本步移除", "ISTD 保護", "無法判定"])
    head.append(el("th", name));
  table.append(head);
  for (const step of preview.steps) {
    const row = el("tr");
    for (const value of [
      step.label,
      step.input,
      step.kept,
      step.removed,
      step.protected,
      step.undetermined,
    ])
      row.append(el("td", String(value)));
    table.append(row);
    if (step.gate_counts)
      host.append(
        el(
          "p",
          `${step.label}：組別 ${groupCounts(step.groups)}，QC ${step.qc_sample_count} 針；` +
            `輸入 ${step.input} 列中 ` +
            [
              ["Stable", "通過", step.gate_counts.stable],
              ["MNAR", "通過", step.gate_counts.mnar],
              ["QC", "刪除", step.gate_counts.qc_deleted],
            ]
              .map(([gate, verb, count]) =>
                count == null ? `${gate} 未套用` : `${gate} ${verb} ${count} 列`,
              )
              .join("、") +
            "。",
        ),
      );
  }
  host.append(table);
  for (const step of preview.steps) host.append(...removalCauses(step));
  for (const step of snapshot.detection.steps.filter(
    (step) => step.unavailable_reason,
  )) {
    const reason = shownReason(step, snapshot.detection);
    host.append(
      el(
        "p",
        `${step.label}：未執行，${preview.feature_count} 列無法判定${reason ? `；${reason}` : "。"}`,
        "subtle",
      ),
    );
  }
}

export function bindCuration() {
  curation = createCurationSession({
    request: api,
    startJob: (kind, values) => analysis.start(kind, values),
    preferences: state.config.preferences.matrix_curation?.steps || {},
    adoptPreferences: (preferences) => updateConfig({ preferences }),
  });
  pathField(
    $("curation-overrides"),
    "source_dir",
    "Untargeted 結果資料夾",
    "folder",
    "",
    "curation-",
  );
  pathField(
    $("curation-overrides"),
    "sample_metadata",
    "樣本資料 TSV",
    "samples",
    "",
    "curation-",
    "預設沿用該次分析的樣本角色、注射順序與排除。",
  );
  sampleLine = $("curation-sample_metadata-row");
  pathField(
    $("curation-overrides"),
    "istd",
    "ISTD 清單（選填）",
    "targets",
    "",
    "curation-",
  );
  pathField(
    $("curation-overrides"), "nucleosides", "自訂核苷清單 TSV（選填）",
    "nucleosides", "", "curation-",
  ).placeholder = "留白使用方法預設";
  let displayedDetection;
  let displayedError;
  let previous;
  curation.subscribe((snapshot) => {
    const last = previous;
    previous = snapshot;
    if (snapshot.preview?.review_follows) {
      if (snapshot.preview !== last?.preview)
        curationPreviewed(snapshot.detection.source_dir);
    } else if (snapshot.settled && (!last?.settled || snapshot.preview !== last.preview ||
        snapshot.runSource !== last.runSource)) {
      curationPreviewSettled(snapshot.runSource);
    }
    if (
      snapshot.detection !== displayedDetection ||
      snapshot.sourceError !== displayedError
    ) {
      displayedDetection = snapshot.detection;
      displayedError = snapshot.sourceError;
      renderCuration(snapshot);
    }
    renderPreview(snapshot);
    showCurationResult();
    lock();
  });
  document.addEventListener("xic:result-opened", (event) => {
    prepareResult(event.detail);
    showResult();
  });
  bindJobButton($("curation-export"), () => curation.export());
  const sourceFields = {
    source_dir: $("curation-source_dir"),
    sample_metadata_path: $("curation-sample_metadata"),
    istd_path: $("curation-istd"),
    nucleoside_path: $("curation-nucleosides"),
  };
  const editSources = (event) => {
    curation.setSources(
      Object.fromEntries(
        Object.entries(sourceFields).map(([key, field]) => [key, field.value]),
      ),
      { refresh: event.type === "change" },
    );
  };
  for (const field of Object.values(sourceFields)) {
    field.addEventListener("input", editSources);
    field.addEventListener("change", editSources);
  }
  const editStep = (event) => {
    const block = event.target.closest("[data-step]");
    if (!block) return;
    const key = block.dataset.step;
    const step = curation.snapshot.detection?.steps.find(
      (step) => step.key === key,
    );
    if (!step) return;
    const preset = $(`curation-${key}-preset`);
    const chosen = step.presets?.find((item) => item.key === preset?.value);
    if (chosen && event.target === preset && event.type === "change")
      for (const parameter of step.parameters) {
        const input = $(`curation-${key}-${parameter.key}`);
        const value = chosen.values[parameter.key];
        if (parameter.kind === "switch") input.checked = value;
        else input.value = String(value);
      }
    curation.setStep(key, {
      enabled: $(`curation-step-${key}`).checked,
      preset: preset?.value ?? "",
      parameters: Object.fromEntries(
        step.parameters.map((parameter) => {
          const input = $(`curation-${key}-${parameter.key}`);
          return [
            parameter.key,
            parameter.kind === "switch" ? input.checked : input.value,
          ];
        }),
      ),
    });
  };
  $("curation-steps").addEventListener("input", editStep);
  $("curation-steps").addEventListener("change", editStep);
}
