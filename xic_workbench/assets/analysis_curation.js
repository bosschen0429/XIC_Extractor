import { createCurationSession } from "./analysis_curation_session.js";
import { showResult } from "./analysis_setup.js";
import { analysis, state, updateConfig } from "./analysis_state.js";
import { offerStatistics } from "./analysis_statistics.js";
import {
  browseUntargetedScope,
  curationPreviewed,
  curationPreviewSettled,
  folderKey,
  openReview,
  showCuration,
} from "./workspace.js";
import {
  $,
  act,
  api,
  el,
  lock,
  pathTail,
  ui,
} from "./analysis_ui.js";

export let curation = null;
const SAMPLE_STEP = "group_presence";
const shownReason = (step, detection) =>
  detection.sample_source || step.key !== SAMPLE_STEP
    ? step.unavailable_reason
    : "";
const chosenFiles = [
  ["sample_metadata", "samples", "樣本資料"],
  ["istd", "targets", "ISTD 清單"],
  ["nucleosides", "nucleosides", "核苷清單"],
];
const fileFor = { group_presence: ["sample_metadata", "samples"], known_nucleosides: ["nucleosides", "nucleosides"] };
function chooseFile(field, kind) {
  const button = el("button", "選擇檔案", "text-button");
  button.type = "button";
  button.dataset.browse = `curation-${field}`;
  button.dataset.kind = kind;
  button.dataset.analysisIdle = "";
  return button;
}
function clearFile(field) {
  const button = el("button", "恢復預設", "text-button");
  button.type = "button";
  button.dataset.clearFile = `curation-${field}`;
  button.dataset.analysisIdle = "";
  button.onclick = () => {
    const input = $(`curation-${field}`);
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  };
  return button;
}

function loadCurationSource(sourceDir) {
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
  const { preview } = curation.snapshot;
  if (!card.hidden)
    card.querySelector("h2").lastChild.textContent =
      preview && !preview.published_matrix ? "上次存到" : "已存到";
  if (wasHidden && !card.hidden) card.scrollIntoView({ block: "nearest" });
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
}
export async function openCuration(evidence, reviewPaths) {
  const page = await openReview(evidence, reviewPaths);
  if (page?.curatable) showCuration();
}
const resultFolder = (page) => page.source.replace(/[\\/][^\\/]+$/, "");
export function prepareResult(page) {
  $("result-curation").hidden = !page.curatable;
  if (page.curatable && page.curation_preview) loadCurationSource(resultFolder(page));
  else if (page.curatable && loadedFor(page)) curation.pause();
  else loadCurationSource("");
}
const loadedFor = (page) =>
  folderKey(curation.snapshot.sources.source_dir) === folderKey(resultFolder(page));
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
  if (error) {
    item("todo", "Alignment 輸出", error);
    for (const [field, kind, label] of chosenFiles) {
      const path = $(`curation-${field}`).value;
      if (path)
        item("todo", label, `選擇的檔案 ${pathTail(path)}`)
          .querySelector("small").append(" ", chooseFile(field, kind), " ", clearFile(field));
    }
  }
  else if (detection) {
    const source = detection.sample_source;
    const samples = item(
      source ? "ok" : "info",
      "樣本資料",
      !source
        ? "未找到；依組別檢出率篩選無法使用"
        : {
            file: `選擇的檔案 ${pathTail(source.label)}`,
            run: `${source.label}（${detection.sample_count} 個樣本，其中 ${detection.study_sample_count} 個研究樣本納入比較）`,
            confirmed: "RAW 資料夾已確認的樣本資訊",
          }[source.kind],
    );
    if (!source) samples.querySelector("small").append(" ", chooseFile(...fileFor.group_presence));
    else if (source.kind === "file")
      samples.querySelector("small").append(" ", chooseFile(...fileFor.group_presence), " ", clearFile("sample_metadata"));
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
        ? "未提供，ISTD 可能被篩掉"
        : `${istd.kind === "file" ? `選擇的檔案 ${pathTail(istd.label)}` : istd.label}（${detection.istd_count} 個 ISTD，一律保留）`,
    );
    if (!istd) istdLine.querySelector("small").append(" ", chooseFile("istd", "targets"));
    else if (istd.kind === "file")
      istdLine.querySelector("small").append(" ", chooseFile("istd", "targets"), " ", clearFile("istd"));
  }
}
const STEP_EFFECTS = {
  same_compound: "同一化合物只留主要離子，移除同位素與加成離子",
  known_nucleosides: "移除清單上的已知核苷",
};
const GATE_RULES = {
  stable_min: (groups) => [groups === 1 ? "這一組檢出率 ≥" : "至少兩組檢出率 ≥", "就保留"],
  mnar_high: () => ["一組檢出率 ≥", ""],
  mnar_low: () => ["且另一組 ≤", "就保留"],
  qc_min: () => ["QC 檢出率 <", "就刪除"],
};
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
        !detection.current_samples,
    ),
  );
  const container = $("curation-steps");
  container.replaceChildren();
  if (!detection) {
    const note = el("p", undefined, error ? "result-warning" : "subtle");
    if (error) note.append(ui.icon("alert"));
    note.append(error || "開啟 Untargeted 結果後列出整理步驟。");
    container.append(note);
    return;
  }
  for (const step of detection.steps) {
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
    toggle.append(input, el("span", step.label));
    toggle.title = step.description;
    block.append(toggle);
    if (STEP_EFFECTS[step.key])
      block.append(el("small", STEP_EFFECTS[step.key], "subtle"));
    if (step.list_label) {
      const list = el("small", step.list_label, "subtle");
      const file = fileFor[step.key];
      if (file && $(`curation-${file[0]}`).value)
        list.append(" ", chooseFile(...file), " ", clearFile(file[0]));
      block.append(list);
    }
    if (unavailable) {
      if (reason) {
        const note = el("p", reason, "subtle");
        if (fileFor[step.key]) note.append(" ", chooseFile(...fileFor[step.key]));
        block.append(note);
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
      field.append(el("span", "嚴格程度"), select);
      presetRow.append(field, marker);
    }
    if (step.groups && Object.keys(step.groups).length)
      block.append(el("small", `組別：${groupCounts(step.groups)}`, "subtle"));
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
        gate.dataset.gate = parameter.key;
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
      const rule = GATE_RULES[parameter.key];
      if (gate && rule) {
        const [before, after] = rule(Object.keys(step.groups || {}).length);
        gate.append(el("span", before), value, el("span", after));
        continue;
      }
      const prefix = gate?.querySelector("strong")?.textContent.split(" ")[0] ?? "";
      const short = parameter.label.replace(prefix, "").replace("門檻", "").trim();
      const holder = gate ?? gates;
      if (short) holder.append(el("span", short, "subtle"));
      holder.append(value);
    }
    for (const line of gates.querySelectorAll(".curation-gate"))
      line.append(el("span", undefined, "curation-gate-count"));
    block.append(el("div", undefined, "curation-effect"));
    if (gates.childElementCount) presetRow.append(gates);
    if (presetRow.childElementCount) block.append(presetRow);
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
export function reloadCuration() {
  curation?.reload();
}
function renderStepEffects(preview) {
  for (const block of $("curation-steps").querySelectorAll("[data-step]")) {
    const step = preview?.steps.find((item) => item.key === block.dataset.step);
    const effect = block.querySelector(".curation-effect");
    effect?.replaceChildren();
    if (step) {
      const aside = [
        step.protected && `ISTD 保護 ${step.protected}`,
        step.undetermined && `無法判定 ${step.undetermined}`,
      ].filter(Boolean);
      effect.append(
        shareBar(preview.feature_count, step.kept, step.removed),
        el("strong", step.removed ? `−${step.removed}` : "0"),
        el("span", `剩 ${step.kept}`),
        el("small", aside.join("、")),
      );
    }
    const counts = step?.gate_counts;
    const texts = counts && {
      stable: counts.stable != null && `通過 ${counts.stable} 列`,
      mnar: counts.mnar != null && `通過 ${counts.mnar} 列`,
      qc: counts.qc_deleted != null &&
        `刪除 ${counts.qc_deleted} 列（QC ${step.qc_sample_count} 針）`,
    };
    for (const gate of block.querySelectorAll("[data-gate]"))
      gate.querySelector(".curation-gate-count").textContent =
        texts?.[gate.dataset.gate] || "";
  }
}
function shareBar(total, kept, removed = 0) {
  const bar = el("div", undefined, "share-bar");
  bar.setAttribute("aria-hidden", "true");
  for (const value of [kept, removed]) {
    const part = el("span");
    part.style.width = `${total ? (value / total) * 100 : 0}%`;
    bar.append(part);
  }
  return bar;
}
function renderPreview(snapshot) {
  const host = $("curation-preview");
  const preview = snapshot.preview;
  $("curation-export").querySelector("span").textContent =
    preview?.published_matrix ? "已存檔" : "儲存整理結果";
  renderStepEffects(preview);
  if (!preview) {
    host.replaceChildren(el("p", snapshot.message));
    return;
  }
  const link = (count, scope) => {
    const linked = count && preview.review_follows;
    const button = el(linked ? "button" : "span", undefined, linked ? "text-button review-link" : "");
    button.append(el("strong", count), " 列");
    if (!linked) return button;
    button.type = "button";
    button.dataset.analysisIdle = "";
    button.onclick = () => browseUntargetedScope(scope);
    return button;
  };
  const kept = el("p", "保留 ", "curation-kept");
  kept.append(link(preview.kept, "matrix"));
  const rest = el("p", undefined, "curation-rest");
  const removed = el("span", "移除 ");
  removed.append(link(preview.removed, "curation_removed"));
  rest.append(el("span", `原始 ${preview.feature_count} 列`), removed);
  host.replaceChildren(kept, shareBar(preview.feature_count, preview.kept), rest);
}

export function bindCuration() {
  curation = createCurationSession({
    request: api,
    startJob: (kind, values) => analysis.start(kind, values),
    preferences: state.config.preferences.matrix_curation?.steps || {},
    adoptPreferences: (preferences) => updateConfig({ preferences }),
  });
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
        snapshot.sources.source_dir !== last.sources.source_dir)) {
      curationPreviewSettled(snapshot.sources.source_dir);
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
    offerStatistics(snapshot);
    lock();
  });
  document.addEventListener("xic:curation-shown", ({ detail: page }) => {
    if (!page.curatable) return;
    if (loadedFor(page)) curation.resume();
    else loadCurationSource(resultFolder(page));
  });
  document.addEventListener("xic:result-opened", (event) => {
    prepareResult(event.detail);
    showResult();
  });
  const save = $("curation-export");
  save.form.onsubmit = (event) => event.preventDefault();
  save.onclick = (event) => {
    event.preventDefault();
    if (!save.form.checkValidity()) {
      save.form.reportValidity();
      return;
    }
    act(() => curation.export());
  };
  const sourceFields = {
    sample_metadata_path: $("curation-sample_metadata"),
    istd_path: $("curation-istd"),
    nucleoside_path: $("curation-nucleosides"),
  };
  const editSources = (event) => {
    curation.setOverrides(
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
