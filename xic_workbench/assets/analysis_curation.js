import { createCurationSession } from "./analysis_curation_session.js";
import { showResult } from "./analysis_setup.js";
import { groupChip } from "./analysis_samples.js";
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
import { compoundPicture, gatePicture } from "./curation_picture.js";
import {
  $,
  act,
  api,
  el,
  iconButton,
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
function chooseFile(field, kind, replacing = false) {
  const button = replacing
    ? iconButton("更換" + chosenFiles.find(([key]) => key === field)[2], "folder")
    : el("button", "選擇檔案", "text-button");
  button.type = "button";
  button.dataset.browse = `curation-${field}`;
  button.dataset.kind = kind;
  button.dataset.analysisIdle = "";
  return button;
}
function clearFile(field) {
  const button = iconButton("恢復預設", "x");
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
  if (!card.hidden) {
    const earlier = Boolean(preview && !preview.published_matrix);
    const title = card.querySelector(".result-title");
    title.textContent = earlier ? "上次存到" : "已存到";
    title.classList.toggle("sr-only", !earlier);
  }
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
  const item = (tone, label, detail, full = detail) => {
    const line = el("li", undefined, tone);
    const body = el("div", undefined, "check-item");
    body.dataset.hint = full;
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
        item("todo", label, pathTail(path))
          .querySelector("small").append(" ", chooseFile(field, kind, true), clearFile(field));
    }
  }
  else if (detection) {
    const source = detection.sample_source;
    const samples = item(
      source ? "ok" : "info",
      "樣本資料",
      !source
        ? "未找到"
        : source.kind === "file"
          ? pathTail(source.label)
          : `研究樣本 ${detection.study_sample_count} / ${detection.sample_count}`,
      !source
        ? "未找到；依組別檢出率篩選無法使用"
        : source.kind === "confirmed" ? "RAW 資料夾已確認的樣本資訊" : source.label,
    );
    const sampleActions = samples.querySelector("small");
    sampleActions.append(" ", chooseFile(...fileFor.group_presence, Boolean(source)));
    if (source?.kind === "file") sampleActions.append(clearFile("sample_metadata"));
    if (detection.current_samples) {
      const use = el("button", "改用目前設定", "text-button current-samples");
      use.type = "button";
      use.dataset.analysisIdle = "";
      use.onclick = () => {
        const field = $("curation-sample_metadata");
        field.value = detection.current_samples;
        field.dispatchEvent(new Event("input", { bubbles: true }));
        field.dispatchEvent(new Event("change", { bubbles: true }));
      };
      samples.querySelector("small").append("；目前的樣本設定已不同 ", use);
    }
    const istd = detection.istd_source;
    const istdLine = item(
      istd ? "ok" : "todo",
      "ISTD 清單",
      !istd
        ? "未提供，ISTD 可能被篩掉"
        : istd.kind === "file" ? pathTail(istd.label) : `${detection.istd_count} 個`,
      istd ? `${istd.label}（${detection.istd_count} 個 ISTD，一律保留）` : undefined,
    );
    const istdActions = istdLine.querySelector("small");
    istdActions.append(" ", chooseFile("istd", "targets", Boolean(istd)));
    if (istd?.kind === "file") istdActions.append(clearFile("istd"));
  }
}
const LIMITS = { stable_min: "≥", mnar_high: "≥", mnar_low: "≤", qc_min: "<" };
const groupTotal = (step) => Object.keys(step.groups || {}).length;
function drawGates(block, step, parameters) {
  for (const gate of block.querySelectorAll("[data-gate]"))
    gate.querySelector(".gate-picture").replaceChildren(
      ...gatePicture(gate.dataset.gate, parameters, groupTotal(step)),
    );
}
function stepSubject(step, reason, colors) {
  const subject = el("div", undefined, "curation-subject");
  const file = fileFor[step.key];
  if (step.key === "same_compound")
    subject.append(compoundPicture("同一化合物只留主要離子，移除同位素與加成離子"));
  if (step.list_label) {
    const [origin, names] = step.list_label.split("：");
    subject.dataset.hint = origin;
    for (const name of (names ?? origin).split("、")) subject.append(el("span", name, "curation-name"));
    if (file) {
      subject.append(chooseFile(...file, true));
      if ($(`curation-${file[0]}`).value) subject.append(clearFile(file[0]));
    }
  }
  const groups = Object.entries(step.groups || {});
  if (groups.some(([name]) => name.length > 18)) subject.classList.add("group-list");
  else if (groups.length > 4) subject.classList.add("group-list", "group-columns");
  for (const [group, count] of groups)
    subject.append(groupChip("span", { group, count, color: colors[group] }));
  if (step.key === SAMPLE_STEP && step.unavailable_reason && !reason)
    subject.append(el("span", "需要樣本資料", "subtle"));
  if (reason) {
    subject.dataset.hint = reason;
    subject.append(file ? chooseFile(...file) : el("span", reason, "subtle"));
  }
  if (step.key === "known_nucleosides") {
    const example = el("a", "Excel 範例");
    example.href = "/examples/dna_dr_nucleosides.xlsx";
    example.download = "";
    example.dataset.hint = "下載 DNA dR 核苷清單，可依方法修改質量與 RT 範圍";
    subject.append(example);
  }
  return subject;
}
function renderCuration(snapshot) {
  const { detection, sourceError: error } = snapshot;
  const list = $("curation-source");
  if (detection || error) renderSources(list, detection, error);
  else list.querySelector(".current-samples")?.remove();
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
    toggle.dataset.hint = step.description;
    input.setAttribute("aria-description", step.description);
    block.append(toggle);
    const subject = stepSubject(step, reason, detection.group_colors);
    if (step.key === "known_nucleosides" && !unavailable && $("curation-nucleosides").value)
      subject.append(el("span", "勾選後才會排除", "curation-reminder subtle"));
    block.append(subject);
    if (unavailable) {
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
        option.dataset.hint = preset.description;
        select.append(option);
      }
      select.value = remembered.preset;
      select.dataset.analysisIdle = "";
      marker = el("small", undefined, "curation-custom");
      field.append(el("span", "嚴格程度"), select);
      presetRow.append(field, marker);
    }
    const gates = el("div", undefined, "curation-gates");
    let gate;
    for (const parameter of step.parameters) {
      const switched = parameter.kind === "switch";
      const value = el("input");
      value.id = `curation-${step.key}-${parameter.key}`;
      value.dataset.hint = parameter.help;
      value.dataset.analysisIdle = "";
      if (switched) {
        value.type = "checkbox";
        value.checked = remembered.parameters[parameter.key];
        gate = el("label", undefined, "curation-gate");
        gate.dataset.gate = parameter.key;
        gate.append(
          value,
          el("strong", parameter.label),
          el("span", undefined, "gate-picture"),
          el("span", undefined, "gate-limits"),
          el("span", undefined, "curation-effect curation-gate-count"),
        );
        gates.append(gate);
        continue;
      }
      value.type = "number";
      value.step = "any";
      value.min = parameter.minimum;
      value.max = parameter.maximum;
      value.value = remembered.parameters[parameter.key];
      value.setAttribute("aria-label", parameter.label);
      (gate?.querySelector(".gate-limits") ?? gates).append(
        el("span", LIMITS[parameter.key] ?? parameter.label, "subtle"), value,
      );
    }
    block.append(el("div", undefined, "curation-effect"));
    if (gates.childElementCount) presetRow.append(gates);
    if (presetRow.childElementCount) block.append(presetRow);
    if (marker) summarizeThresholds(step, remembered, marker);
    drawGates(block, step, remembered.parameters);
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
  marker.dataset.hint = changed.map((parameter) => parameter.label).join("、");
}
export function reloadCuration() {
  curation?.reload();
}
function fillEffect(host, total, kept, removed, note = "", meaning = "") {
  host.dataset.hint = meaning;
  host.toggleAttribute("data-removed", removed > 0);
  host.replaceChildren(
    shareBar(total, kept, removed),
    el("strong", removed ? `−${removed}` : String(kept)),
    el("small", note),
  );
}
function renderStepEffects(preview) {
  const total = preview?.feature_count;
  for (const block of $("curation-steps").querySelectorAll("[data-step]")) {
    const step = preview?.steps.find((item) => item.key === block.dataset.step);
    const effect = block.querySelector(":scope > .curation-effect");
    effect?.replaceChildren();
    effect?.removeAttribute("data-hint");
    if (step)
      fillEffect(
        effect, total, step.kept, step.removed,
        step.undetermined ? `無法判定 ${step.undetermined}` : "",
        `移除 ${step.removed} 列，剩 ${step.kept} 列`,
      );
    const counts = step?.gate_counts;
    for (const gate of block.querySelectorAll("[data-gate]")) {
      const host = gate.querySelector(".curation-gate-count");
      const key = gate.dataset.gate;
      host.replaceChildren();
      host.removeAttribute("data-hint");
      if (key === "qc" && counts?.qc_deleted != null)
        fillEffect(host, total, 0, counts.qc_deleted, `QC ${step.qc_sample_count} 針`, `刪除 ${counts.qc_deleted} 列`);
      else if (counts?.[key] != null)
        fillEffect(host, total, counts[key], 0, "", `通過 ${counts[key]} 列`);
    }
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
    preview?.published_matrix ? "已儲存整理結果" : "儲存整理結果";
  renderStepEffects(preview);
  const undo = snapshot.previousKept != null && !preview?.published_matrix
    ? el("button", `復原調整（原保留 ${snapshot.previousKept} 列）`, "text-button")
    : null;
  if (undo) {
    undo.id = "curation-undo";
    undo.type = "button";
    undo.dataset.analysisIdle = "";
    undo.onclick = () => {
      curation.undoStep();
      renderCuration(curation.snapshot);
    };
  }
  if (!preview) {
    const note = el("p", snapshot.message);
    if (undo) note.append(" ", undo);
    host.replaceChildren(note);
    return;
  }
  const link = (label, count, scope) => {
    const linked = count && preview.review_follows;
    const button = el(linked ? "button" : "span", undefined, linked ? "text-button review-link" : "");
    button.append(`${label} `, el("strong", count));
    if (!linked) return button;
    button.type = "button";
    button.dataset.analysisIdle = "";
    button.onclick = () => browseUntargetedScope(scope);
    return button;
  };
  const kept = el("p", undefined, "curation-kept");
  kept.append(link("保留", preview.kept, "matrix"), el("span", `/ ${preview.feature_count}`, "subtle"));
  if (preview.protected) {
    const istd = el("span", undefined, "curation-istd");
    istd.dataset.hint = `ISTD 對應的 ${preview.protected} 列一律保留`;
    istd.append(ui.icon("lock"), `ISTD ${preview.protected}`);
    kept.append(istd);
  }
  kept.append(link("移除", preview.removed, "curation_removed"));
  if (preview.published_matrix)
    kept.insertBefore(ui.excelLink(preview.published_matrix, "匯出整理後矩陣 Excel"), kept.lastChild);
  if (undo) kept.insertBefore(undo, kept.lastChild);
  const bar = shareBar(preview.feature_count, preview.kept, preview.removed);
  for (const [part, link] of [[bar.firstChild, kept.firstChild], [bar.lastChild, kept.lastChild]]) {
    part.dataset.hint = link.textContent;
    if (link.matches("button")) {
      part.className = "review-segment";
      part.onclick = () => link.click();
    }
  }
  host.replaceChildren(kept, bar);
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
    if (event.target === preset && event.type === "input") return;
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
    drawGates(block, step, values.parameters);
    curation.setStep(key, values, { immediate: event.target.type !== "number" });
  };
  $("curation-steps").addEventListener("input", editStep);
  $("curation-steps").addEventListener("change", editStep);
}
