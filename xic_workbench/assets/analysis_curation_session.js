const browserClock = {
  setTimeout: (callback, delay) => setTimeout(callback, delay),
  clearTimeout: (timer) => clearTimeout(timer),
};
function freeze(value) {
  if (value && typeof value === "object") {
    Object.freeze(value);
    for (const child of Object.values(value)) freeze(child);
  }
  return value;
}
const owned = (value) => freeze(structuredClone(value));

export function createCurationSession(
  { request, startJob, preferences = {}, adoptPreferences = () => {} },
  clock = browserClock,
) {
  const emptySources = {
    source_dir: "", sample_metadata_path: "", istd_path: "", nucleoside_path: "",
  };
  let sources = owned(emptySources);
  let detection = null;
  let settings = owned({});
  let previousPreview = null;
  let remembered = owned(preferences);
  let approved = null;
  let preview = null;
  let sourceError = "";
  let requestFailed = false;
  let message = "開啟 Untargeted 結果後才能整理。";
  let revision = 0;
  let requestPending = false;
  let timer = null;
  let exporting = false;
  let disposed = false;
  let paused = false;
  const listeners = new Set();

  function snapshot() {
    return Object.freeze({
      sources,
      detection,
      settings,
      previousKept: previousPreview?.kept,
      preview,
      sourceError,
      requestFailed,
      message,
      exporting,
      settled: !requestPending && timer === null,
      canExport: !disposed && !exporting && approved?.revision === revision
        && Boolean(approved.previewId),
    });
  }
  let current = snapshot();
  function publish() {
    current = snapshot();
    for (const listener of listeners) listener(current);
  }
  function schedule(delay = 300) {
    if (timer !== null) clock.clearTimeout(timer);
    timer = null;
    if (!disposed && !paused && sources.source_dir)
      timer = clock.setTimeout(refresh, delay);
  }
  function invalidate() {
    revision += 1;
    requestFailed = false;
    approved = null;
    preview = null;
    message = sources.source_dir
      ? "正在更新預覽…"
      : "開啟 Untargeted 結果後才能整理。";
  }
  function replaceSources(values) {
    previousPreview = null;
    paused = false;
    if (values.source_dir !== sources.source_dir) settings = owned({});
    else if (detection)
      settings = owned(Object.fromEntries(detection.steps
        .filter((step) => !step.unavailable_reason)
        .map((step) => [step.key, settings[step.key]])));
    sources = owned(values);
    detection = null;
    sourceError = "";
    invalidate();
    schedule();
    publish();
  }
  function stepSettingsFor(steps) {
    const draft = {};
    for (const step of steps) {
      const saved = settings[step.key] ?? remembered[step.key];
      const preset = step.presets?.find(
        (item) => item.key === saved?.preset,
      ) ?? step.presets?.find((item) => item.default);
      const parameters = {};
      for (const parameter of step.parameters) {
        const value =
          saved?.parameters?.[parameter.key] ?? preset?.values[parameter.key];
        parameters[parameter.key] =
          parameter.kind === "switch"
            ? Boolean(value)
            : String(value ?? "");
      }
      draft[step.key] = {
        enabled:
          !step.unavailable_reason &&
          (saved?.enabled ?? step.key !== "known_nucleosides"),
        preset: preset?.key ?? "",
        parameters,
      };
    }
    return owned(draft);
  }
  function requestDraft() {
    const steps = {};
    const saved = structuredClone(remembered);
    for (const step of detection.steps) {
      if (step.unavailable_reason) continue;
      const { enabled, preset, parameters: draft } = settings[step.key];
      const parameters = {};
      for (const parameter of step.parameters) {
        if (parameter.kind === "switch") {
          parameters[parameter.key] = draft[parameter.key];
          continue;
        }
        const value = draft[parameter.key].trim();
        if (enabled && value === "")
          throw new Error(`請輸入「${step.label}」的${parameter.label}。`);
        if (enabled && step.key === "group_presence" && !(Number(value) >= 0 && Number(value) <= 1))
          throw new Error(`${parameter.label}請輸入 0–100%。`);
        if (value !== "") parameters[parameter.key] = Number(value);
      }
      saved[step.key] = preset
        ? { enabled, preset, parameters }
        : { enabled, parameters };
      if (enabled) steps[step.key] = preset ? { preset, ...parameters } : parameters;
    }
    if (!Object.keys(steps).length)
      throw new Error("請至少啟用一個可用的整理步驟。");
    return owned({
      revision,
      remembered: saved,
      values: {
        ...sources,
        source_dir: detection.source_dir,
        steps,
      },
    });
  }
  async function refresh() {
    timer = null;
    if (disposed || requestPending || !sources.source_dir) return;
    const kind = detection ? "preview" : "source";
    let draft;
    if (kind === "preview") {
      try {
        draft = requestDraft();
      } catch (error) {
        message = error.message;
        publish();
        return;
      }
    }
    const requestRevision = revision;
    requestPending = true;
    message =
      kind === "source"
        ? "正在讀取整理來源…"
        : "正在計算預覽…";
    publish();
    let response;
    let failure;
    try {
      response = await request(
        `/api/matrix-curation/${kind}`,
        kind === "source" ? sources : draft.values,
      );
    } catch (error) {
      failure = error;
    }
    requestPending = false;
    if (disposed) return;
    if (requestRevision !== revision) {
      schedule();
      return;
    }
    if (response?.superseded) {
      schedule();
      publish();
      return;
    }
    if (failure) {
      requestFailed = true;
      message = failure.message;
      if (kind === "source") sourceError = message;
      publish();
      return;
    }
    if (kind === "source") {
      detection = owned(response);
      settings = stepSettingsFor(detection.steps);
      message = "正在更新預覽…";
      schedule(0);
      publish();
    } else {
      approved = {
        revision: draft.revision,
        remembered: draft.remembered,
        previewId: response.preview_id,
      };
      preview = owned(response);
      message = "";
      publish();
    }
  }

  return Object.freeze({
    get snapshot() {
      return current;
    },
    subscribe(listener) {
      listeners.add(listener);
      listener(current);
      return () => listeners.delete(listener);
    },
    load(sourceDir) {
      if (disposed) return;
      replaceSources({ ...emptySources, source_dir: sourceDir.trim() });
      schedule(0);
    },
    pause() {
      if (disposed) return;
      paused = true;
      invalidate();
      schedule();
      publish();
    },
    resume() {
      if (disposed || !paused) return;
      replaceSources(sources);
      schedule(0);
    },
    reload() {
      if (disposed) return;
      replaceSources(sources);
      schedule(0);
    },
    retry() {
      if (!requestFailed || disposed) return;
      sourceError = "";
      invalidate();
      schedule(0);
      publish();
    },
    setOverrides(values, { refresh = false } = {}) {
      if (disposed) return;
      const next = { ...sources };
      for (const key of Object.keys(sources))
        if (key !== "source_dir") next[key] = values[key].trim();
      if (
        refresh ||
        sourceError ||
        Object.keys(next).some((key) => next[key] !== sources[key])
      )
        replaceSources(next);
      if (refresh) schedule(0);
    },
    undoStep() {
      if (!previousPreview || disposed || exporting) return;
      settings = previousPreview.settings;
      previousPreview = null;
      invalidate();
      schedule(0);
      publish();
    },
    setStep(key, values, { immediate = false } = {}) {
      const step = detection?.steps.find((step) => step.key === key);
      if (disposed || !step || step.unavailable_reason) return;
      const previous = settings[key];
      if (
        previous.enabled === values.enabled &&
        previous.preset === values.preset &&
        step.parameters.every((parameter) =>
          previous.parameters[parameter.key] === values.parameters[parameter.key],
        )
      )
        return;
      if (preview) previousPreview = { settings, kept: preview.kept };
      settings = owned({ ...settings, [key]: values });
      invalidate();
      schedule(immediate ? 0 : 300);
      publish();
    },
    async export() {
      if (!current.canExport)
        throw new Error("預覽更新中，請稍候。");
      const submitted = approved;
      exporting = true;
      publish();
      try {
        const preferences = await request("/api/preferences", {
          matrix_curation: { steps: submitted.remembered },
        });
        remembered = submitted.remembered;
        adoptPreferences(preferences);
        if (disposed || submitted.revision !== revision)
          throw new Error("設定已變更，請等新預覽完成。");
        return await startJob("curation", { preview_id: submitted.previewId });
      } catch (error) {
        if (error.code === "curation_preview_stale" && !disposed && submitted.revision === revision) {
          replaceSources(sources);
          schedule(0);
        }
        throw error;
      } finally {
        exporting = false;
        publish();
      }
    },
    dispose() {
      disposed = true;
      revision += 1;
      if (timer !== null) clock.clearTimeout(timer);
      timer = null;
      listeners.clear();
      current = snapshot();
    },
  });
}
