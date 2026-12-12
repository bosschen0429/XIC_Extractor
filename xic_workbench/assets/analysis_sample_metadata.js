const pages = ["targeted", "untargeted"];
const empty = () =>
  Object.freeze({
    rows: Object.freeze([]),
    overview: null,
    source: "",
    summary: null,
  });
function freeze(value) {
  if (value && typeof value === "object") {
    Object.freeze(value);
    for (const child of Object.values(value)) freeze(child);
  }
  return value;
}
const owned = (value) => freeze(structuredClone(value));
const stemKey = (stem) => stem.toLowerCase();

export function createSampleMetadata({ request, inputs, jobBusy = () => false }) {
  const sets = Object.fromEntries(pages.map((page) => [page, empty()]));
  const revisions = { targeted: 0, untargeted: 0 };
  const saves = new Map();
  const inFlightReads = new Map();
  const listeners = new Set();
  let pendingWrites = 0;
  let jobRead = null;
  let editorRead = null;

  function publish(changed, replaced = false) {
    for (const listener of listeners) listener({ pages: changed, replaced });
  }
  function captureRead(page, paths = inputs(page)) {
    return { page, paths: { ...paths }, revisions: { ...revisions } };
  }
  function beginRead(page, paths) {
    revisions[page] += 1;
    return captureRead(page, paths);
  }
  const matching = (page, paths) =>
    Object.entries(paths).every(([key, value]) => inputs(page)[key] === value);
  const current = (read) =>
    revisions[read.page] === read.revisions[read.page] &&
    matching(read.page, read.paths);

  function mirror(read, confirmed) {
    const changed = [read.page];
    for (const other of pages) {
      const same =
        inputs(other).sequence_source === read.paths.sequence_source;
      if (
        other !== read.page &&
        (confirmed || same) &&
        inputs(other).raw_dir === read.paths.raw_dir &&
        revisions[other] === read.revisions[other]
      ) {
        revisions[other] += 1;
        sets[other] = Object.freeze({
          ...sets[read.page],
          summary: same ? sets[read.page].summary : sets[other].summary,
        });
        changed.push(other);
      }
    }
    return changed;
  }
  function adopt(read, result) {
    if (
      !current(read) ||
      (result.input_paths && !matching(read.page, result.input_paths))
    )
      return false;
    sets[read.page] = owned({
      rows: result.samples,
      overview: result.overview || null,
      source: result.summary?.annotation_source || "",
      summary: result.summary || null,
    });
    publish(mirror(read, result.summary?.confirmed), true);
    return true;
  }
  function adoptAnnotations(read, samples, overview) {
    const { page } = read;
    const byStem = new Map(samples.map((row) => [stemKey(row.raw_stem), row]));
    sets[page] = owned({
      ...sets[page],
      rows: sets[page].rows.map((row) => ({
        ...row,
        ...byStem.get(stemKey(row.raw_stem)),
        raw_stem: row.raw_stem,
        sample_name: row.sample_name,
        injection_order: row.injection_order,
      })),
      overview,
      source: "confirmed",
      summary: {
        ...sets[page].summary,
        annotation_source: "confirmed",
        confirmed: true,
      },
    });
    publish(mirror(read, true), true);
  }

  function requireWritable() {
    if (jobBusy()) throw new Error("請等待目前工作完成或先停止。");
  }
  async function writeFolder(rawDir, send, accept) {
    pendingWrites += 1;
    publish([]);
    const saving = (saves.get(rawDir) || Promise.resolve()).then(send, send);
    saves.set(rawDir, saving);
    try {
      return accept(await saving);
    } finally {
      pendingWrites -= 1;
      if (saves.get(rawDir) === saving) saves.delete(rawDir);
      publish([]);
    }
  }

  return Object.freeze({
    forPage: (page) => sets[page],
    get saving() {
      return pendingWrites > 0;
    },
    get canEdit() {
      return !jobBusy();
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    interrupt(page) {
      revisions[page] += 1;
    },
    clear(page) {
      revisions[page] += 1;
      sets[page] = empty();
      publish([page], true);
    },
    async preview(page, validate = () => true, refreshHeaders = false) {
      const paths = inputs(page);
      const { raw_dir, sequence_source } = paths;
      const read = beginRead(page, { raw_dir, sequence_source });
      if (!(await validate()) || !current(read)) return false;
      const result = await request("/api/samples/preview", read.paths);
      if (!refreshHeaders) return adopt(read, result);
      if (!current(read) || !matching(page, paths)) return false;
      if (result.summary?.confirmed) adopt(read, result);
      return this.readHeaders(page).catch(() => false);
    },
    async refreshEditor(page) {
      const read = captureRead(page);
      editorRead = read;
      if (!sets[page].rows.length) return "relist";
      const { raw_dir, sequence_source } = read.paths;
      const listed = await request("/api/samples/preview", {
        raw_dir,
        sequence_source,
      });
      if (editorRead !== read || !matching(page, read.paths)) return "stale";
      if (!current(read)) return sets[page].rows.length ? "ready" : "stale";
      const known = new Set(sets[page].rows.map((row) => stemKey(row.raw_stem)));
      const found = new Set(listed.samples.map((row) => stemKey(row.raw_stem)));
      if (known.size !== found.size || [...found].some((stem) => !known.has(stem)))
        return "relist";
      if (listed.summary.confirmed) {
        const unmatched = new Set(listed.summary.unmatched_raw_stems.map(stemKey));
        revisions[page] += 1;
        adoptAnnotations(
          read,
          listed.samples.filter((row) => !unmatched.has(stemKey(row.raw_stem))),
          listed.overview,
        );
      }
      return "ready";
    },
    readHeaders(page) {
      const paths = inputs(page);
      const active = inFlightReads.get(page);
      if (
        active &&
        Object.entries(active.paths).every(([key, value]) => paths[key] === value)
      ) {
        return active.promise;
      }
      const promise = (async () => {
        for (let attempt = 0; attempt < 3; attempt++) {
          const read = beginRead(page, inputs(page));
          if (!read.paths.dll_dir) return false;
          const result = await request("/api/samples/read", read.paths);
          if (adopt(read, result)) return true;
          if (!matching(page, read.paths)) return false;
          await (saves.get(read.paths.raw_dir) || Promise.resolve()).catch(() => {});
        }
        return false;
      })().finally(() => {
        if (inFlightReads.get(page) === entry) inFlightReads.delete(page);
      });
      const entry = { paths: { ...paths }, promise };
      inFlightReads.set(page, entry);
      return promise;
    },
    prepareJob({ page, raw_dir, dll_dir, sequence_source }) {
      const read = beginRead(page, { raw_dir, dll_dir, sequence_source });
      return (job) => {
        jobRead = { id: job.job_id, read };
      };
    },
    async completeJob(job, resumed = false) {
      const read = jobRead?.id === job.job_id ? jobRead.read : null;
      jobRead = null;
      if (job.status !== "succeeded") return false;
      if (read) return adopt(read, job.result);
      const { page, input_paths } = job.result;
      if (resumed && inputs(page).raw_dir === input_paths.raw_dir) {
        if (inputs(page).dll_dir) await this.readHeaders(page);
        else await this.preview(page);
      }
      return false;
    },
    async edit(page, stems, changes) {
      requireWritable();
      const set = sets[page];
      if (!stems.length || !set.rows.length) return;
      const selected = new Set(stems);
      const patch = owned(changes);
      const rows = Object.freeze(
        set.rows.map((row) =>
          selected.has(row.raw_stem) ? Object.freeze({ ...row, ...patch }) : row,
        ),
      );
      const changed = pages.filter((other) => sets[other].rows === set.rows);
      for (const other of changed) {
        revisions[other] += 1;
        sets[other] = Object.freeze({ ...sets[other], rows });
      }
      const read = captureRead(page);
      const rawDir = read.paths.raw_dir;
      publish(changed);
      return writeFolder(
        rawDir,
        () =>
          request("/api/samples/save", {
            ...read.paths,
            stems: [...selected],
            changes: patch,
          }),
        (saved) => {
          if (!current(read)) return;
          adoptAnnotations(read, saved.samples, saved.overview);
        },
      );
    },
  });
}
