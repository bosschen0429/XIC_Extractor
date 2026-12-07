import { createCurationSession } from "./analysis_curation_session.js";
import { showResult } from "./analysis_setup.js";
import { analysis, state, updateConfig } from "./analysis_state.js";
import {
  browseUntargetedScope,
  curationPreviewed,
  curationPreviewSettled,
  folderKey,
  followsReview,
  showBatchOverview,
} from "./workspace.js";
import {
  $,
  act,
  api,
  el,
  lock,
  pathField,
  pathTail,
  ui,
} from "./analysis_ui.js";

export let curation = null;
const SAMPLE_STEP = "group_presence";
const shownReason = (step, detection) =>
  detection.sample_source || step.key !== SAMPLE_STEP
    ? step.unavailable_reason
    : "";
const fileFor = { group_presence: ["sample_metadata", "samples"], known_nucleosides: ["nucleosides", "nucleosides"] };
function chooseFile(field, kind) {
  const button = el("button", "選擇檔案", "text-button");
  button.type = "button";
  button.dataset.browse = `curation-${field}`;
  button.dataset.kind = kind;
  button.dataset.analysisIdle = "";
  return button;
}

export function loadCurationSource(sourceDir) {
  $("curation-source_dir").value = sourceDir;
  $("curation-sample_metadata").value = "";
  $("curation-istd").value = "";
  $("curation-nucleosides").value = "";
  curation.load(sourceDir);
}
export function showCurationResult() {
  const curated = analysis.snapshot.results.curation;
  const card = $("curation-result");
  const wasHidden = card.hidden;
  card.hidden =
    !curated ||
    folderKey(curated.source_dir) !==
      folderKey(curation.snapshot.sources.source_dir);
  if (wasHidden && !card.hidden) card.scrollIntoView({ block: "nearest" });
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
}
let openedForSource = false;
export function openCuration(sourceDir) {
  openedForSource = !$("result-curation").open;
  showResult();
  showBatchOverview();
  $("result-curation").hidden = false;
  $("result-curation").open = true;
  $("result-curation").scrollIntoView({ behavior: "smooth" });
  return loadCurationSource(sourceDir);
}
const curationFolder = (page) => page.source.replace(/[\\/][^\\/]+$/, "");
export function prepareResult(page) {
  const panel = $("result-curation");
  const load = () => {
    const folder = curationFolder(page);
    if (curation.snapshot.runSource !== folder)
      act(() => loadCurationSource(folder));
    else curation.setSources(curation.snapshot.sources, { refresh: true });
  };
  panel.hidden = page.overview?.kind !== "untargeted";
  panel.ontoggle = () => {
    if (openedForSource) openedForSource = false;
    else if (panel.open && !page.curatable) load();
  };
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
    if (!source) samples.querySelector("small").append(" ", chooseFile(...fileFor.group_presence));
    if (detection.current_samples) {
      const use = el("button", "改用目前的樣本設定", "text-button current-samples");
      use.type = "button";
      use.dataset.analysisIdle = "";
      use.onclick = () => {
        const field = $("curation-sample_metadata");
        field.value = detection.current_samples;
        field.dispatchEvent(new Event("input", { bubbles: true }));
        field.dispatchEvent(new Event("change", { bubbles: true }));
      };
      samples.querySelector("small").append("；RAW 資料夾目前的樣本設定已不同 ", use);
    }
    const istd = detection.istd_source;
    const istdLine = item(
      istd ? "ok" : "todo",
      "ISTD 清單",
      !istd
        ? "本次未宣告"
        : `${istd.kind === "file" ? `選擇的檔案 ${pathTail(istd.label)}` : istd.label}（${detection.istd_count} 個 ISTD，一律保留）`,
    );
    if (!istd) istdLine.querySelector("small").append(" ", chooseFile("istd", "targets"));
  }
}
function renderCuration(snapshot) {
  const { detection, sourceError: error } = snapshot;
  const list = $("curation-source");
  if (detection || error) renderSources(list, detection, error);
  else list.querySelector(".current-samples")?.remove();
  $("curation-source-step").classList.toggle(
    "carried",
    Boolean(
      detection &&
        !error &&
        detection.sample_source?.kind === "run" &&
        detection.istd_source &&
        !detection.current_samples &&
        snapshot.sources.source_dir === snapshot.runSource,
    ),
  );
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
    if (unavailable) {
      if (reason) {
        const warning = el("p", undefined, "result-warning");
        warning.append(ui.icon("alert"), `目前無法使用：${reason}`);
        if (fileFor[step.key]) warning.append(" ", chooseFile(...fileFor[step.key]));
        block.append(warning);
      }
      container.append(block);
      continue;
    }
    const presetRow = el("div", undefined, "curation-preset-row");
    let marker;
    if (step.presets?.length) {
      const field = el("label", undefined, "curation-inline");
      const select = el("select");
      select.id = `curation-${step.key}-preset`;
      for (const preset of step.presets) {
        const option = el("option", preset.label);
        option.value = preset.key;
        option.title = preset.description;
        select.append(option);
      }
      select.value = remembered.preset;
      select.dataset.analysisIdle = "";
      marker = el("small", undefined, "curation-custom");
      field.append(el("span", "Preset"), select);
      presetRow.append(field, marker);
    }
    if (step.groups && Object.keys(step.groups).length)
      presetRow.append(el("small", `組別（未排除研究樣本）：${groupCounts(step.groups)}`, "subtle"));
    if (presetRow.childElementCount) block.append(presetRow);
    const gates = el("div", undefined, "curation-gates");
    let gate;
    for (const parameter of step.parameters) {
      const switched = parameter.kind === "switch";
      const value = el("input");
      value.id = `curation-${step.key}-${parameter.key}`;
      value.title = parameter.help;
      value.dataset.analysisIdle = "";
      if (switched) {
        value.type = "checkbox";
        value.checked = remembered.parameters[parameter.key];
        gate = el("label", undefined, "curation-gate");
        gate.append(value, el("strong", parameter.label));
        gates.append(gate);
        continue;
      }
      value.type = "number";
      value.step = "any";
      value.min = parameter.minimum;
      value.max = parameter.maximum;
      value.value = remembered.parameters[parameter.key];
      value.setAttribute("aria-label", parameter.label);
      const prefix = gate?.querySelector("strong")?.textContent.split(" ")[0] ?? "";
      const short = parameter.label.replace(prefix, "").replace("門檻", "").trim();
      const holder = gate ?? gates;
      if (short) holder.append(el("span", short, "subtle"));
      holder.append(value);
    }
    if (gates.childElementCount) block.append(gates);
    if (marker) summarizeThresholds(step, remembered, marker);
    container.append(block);
  }
}
function summarizeThresholds(step, values, marker) {
  const preset = step.presets?.find((item) => item.key === values.preset);
  const changed = step.parameters.filter((parameter) => {
    const value = values.parameters[parameter.key];
    const base = preset?.values[parameter.key];
    return parameter.kind === "switch"
      ? Boolean(value) !== Boolean(base)
      : value === "" || Number(value) !== Number(base);
  });
  marker.textContent = preset && changed.length ? "已自訂" : "";
  marker.title = changed.map((parameter) => parameter.label).join("、");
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
let breakdownOpen = false;
let deliveryPending = false;
function deliver(artifact) {
  const link = document.createElement("a");
  link.href = artifact.url;
  link.download = artifact.name;
  link.addEventListener("click", ui.downloadResult);
  link.click();
}
export function deliverCuratedMatrix(curated) {
  if (!deliveryPending) return;
  const matrix = (curated.artifacts || []).find(
    (artifact) => artifact.path === curated.matrix_tsv,
  );
  if (!matrix) return;
  deliveryPending = false;
  deliver(matrix);
  curation.setSources(curation.snapshot.sources, { refresh: true });
}
function renderPreview(snapshot) {
  const host = $("curation-preview");
  const preview = snapshot.preview;
  $("curation-export").querySelector("span").textContent = preview
    ? `下載整理後矩陣（${preview.kept} 列）`
    : "下載整理後矩陣";
  if (!preview) {
    host.textContent = snapshot.message;
    return;
  }
  const link = (text, scope, cause = "") => {
    if (!preview.review_follows || !followsReview(snapshot.detection?.source_dir)) return text;
    const button = el("button", text, "text-button review-link");
    button.type = "button";
    button.dataset.analysisIdle = "";
    button.onclick = () => browseUntargetedScope(scope, cause);
    return button;
  };
  const summary = el("p");
  summary.append(
    `原始 ${preview.feature_count} 列 → 保留 `,
    link(`${preview.kept} 列`, "matrix"),
    "、移除 ",
    preview.removed ? link(`${preview.removed} 列`, "curation_removed") : "0 列",
    "。",
  );
  host.replaceChildren(summary);
  const counts = el("ul", undefined, "curation-step-counts");
  const table = el("table");
  const head = el("tr");
  for (const name of ["步驟", "輸入", "保留", "本步移除", "ISTD 保護", "無法判定"])
    head.append(el("th", name));
  table.append(head);
  const breakdown = el("details", undefined, "curation-breakdown");
  const scroll = el("div", undefined, "table-scroll");
  scroll.append(table);
  breakdown.append(el("summary", "各步驟明細"), scroll);
  for (const step of preview.steps) {
    const line = el("li", `${step.label}：移除 `);
    if (!step.removed) line.append("0 列");
    else if (!step.causes?.length) line.append(link(`${step.removed} 列`, "curation_removed", step.key));
    else {
      line.append(`${step.removed} 列（`);
      step.causes.forEach((cause, index) =>
        line.append(index ? "、" : "", link(`${cause.label} ${cause.count}`, "curation_removed", cause.key)),
      );
      line.append("）");
    }
    counts.append(line);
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
      breakdown.append(
        el(
          "p",
          `${step.label}：QC ${step.qc_sample_count} 針；輸入 ${step.input} 列中 ` +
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
    breakdown.append(...removalCauses(step));
  }
  host.append(counts);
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
  breakdown.open = breakdownOpen;
  breakdown.addEventListener("toggle", () => {
    breakdownOpen = breakdown.open;
  });
  host.append(breakdown);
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
    renderPreview(curation.snapshot);
    showResult();
  });
  document.addEventListener("xic:adjust-curation", (event) => {
    const folder = curationFolder(event.detail);
    if (folderKey(curation.snapshot.sources.source_dir) !== folderKey(folder))
      act(() => loadCurationSource(folder));
  });
  const download = $("curation-export");
  download.form.onsubmit = (event) => event.preventDefault();
  download.onclick = (event) => {
    event.preventDefault();
    const published = curation.snapshot.preview?.published_matrix;
    if (published) return deliver(published);
    const panel = $("result-curation");
    if (!download.form.checkValidity()) {
      panel.open = true;
      download.form.reportValidity();
      return;
    }
    act(async () => {
      deliveryPending = true;
      try {
        await curation.export();
      } catch (error) {
        deliveryPending = false;
        throw error;
      }
    });
  };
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
    const values = {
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
    };
    const marker = block.querySelector(".curation-custom");
    if (marker) summarizeThresholds(step, values, marker);
    curation.setStep(key, values);
  };
  $("curation-steps").addEventListener("input", editStep);
  $("curation-steps").addEventListener("change", editStep);
}
