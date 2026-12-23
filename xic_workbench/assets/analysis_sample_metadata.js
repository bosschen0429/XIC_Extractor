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
const stemsMissingFrom = (rows, others) => {
  const known = new Set(others.map((row) => stemKey(row.raw_stem)));
  return rows.map((row) => row.raw_stem).filter((stem) => !known.has(stemKey(stem)));
};

export function createSampleMetadata({ request, inputs, jobBusy = () => false }) {
  const sets = Object.fromEntries(pages.map((page) => [page, empty()]));
  const revisions = { targeted: 0, untargeted: 0 };
  const saves = new Map();
  const inFlightReads = new Map();
  const listeners = new Set();
  const readsInFolder = new Map();
  const readErrors = new Map();
  let folderChange = null;
  let pendingWrites = 0;
  let jobRead = null;
  let editorRead = null;

  function publish(changed, replaced = false) {
    for (const listener of listeners) listener({ pages: changed, replaced });
  }
  async function reading(rawDir, read) {
    readsInFolder.set(rawDir, (readsInFolder.get(rawDir) || 0) + 1);
    readErrors.delete(rawDir);
    publish(pages);
    try {
      return await read();
    } catch (error) {
      readErrors.set(rawDir, error.message);
      throw error;
    } finally {
      const left = readsInFolder.get(rawDir) - 1;
      if (left) readsInFolder.set(rawDir, left);
      else readsInFolder.delete(rawDir);
      publish(pages);
    }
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
          summary: same
            ? sets[read.page].summary
            : sets[other].summary?.annotation_source === "confirmed"
              ? {
                  ...sets[other].summary,
                  unmatched_raw_stems: sets[read.page].summary.unmatched_raw_stems,
                }
              : sets[other].summary,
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
        unmatched_raw_stems: (sets[page].summary?.unmatched_raw_stems || []).filter(
          (stem) => !byStem.has(stemKey(stem)),
        ),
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

  function unconfirmedStems(page) {
    const { summary } = sets[page];
    return summary?.annotation_source === "confirmed"
      ? summary.unmatched_raw_stems || []
      : [];
  }

  return Object.freeze({
    forPage: (page) => sets[page],
    folderState(page) {
      const rawDir = inputs(page).raw_dir;
      if (sets[page].rows.length) return { kind: "listed" };
      if (readsInFolder.has(rawDir) || jobRead?.read.paths.raw_dir === rawDir)
        return { kind: "reading" };
      if (readErrors.has(rawDir))
        return { kind: "failed", message: readErrors.get(rawDir) };
      return { kind: sets[page].summary ? "empty" : "unread" };
    },
    folderChanges(page) {
      const seen =
        folderChange?.raw_dir === inputs(page).raw_dir ? folderChange : null;
      return {
        added: [...new Set([...(seen?.added || []), ...unconfirmedStems(page)])],
        removed: seen?.removed || [],
      };
    },
    async sameAsFolder(page) {
      const { rows } = sets[page];
      if (!rows.length) return true;
      const { paths } = captureRead(page);
      const { raw_dir, sequence_source } = paths;
      const listed = await request("/api/samples/preview", {
        raw_dir,
        sequence_source,
      });
      if (!matching(page, paths)) return false;
      const added = stemsMissingFrom(listed.samples, rows);
      const removed = stemsMissingFrom(rows, listed.samples);
      if (!added.length && !removed.length) return true;
      const changed = pages.filter((other) => inputs(other).raw_dir === raw_dir);
      for (const other of changed) {
        revisions[other] += 1;
        sets[other] = empty();
      }
      folderChange = { raw_dir, added, removed };
      publish(changed, true);
      return false;
    },
    acceptFolder() {
      folderChange = null;
      publish(pages);
    },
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
      folderChange = null;
      publish([page], true);
    },
    async preview(page, validate = () => true, refreshHeaders = false) {
      const paths = inputs(page);
      const { raw_dir, sequence_source } = paths;
      const read = beginRead(page, { raw_dir, sequence_source });
      if (!(await validate()) || !current(read)) return false;
      return reading(raw_dir, async () => {
        const result = await request("/api/samples/preview", read.paths);
        if (!refreshHeaders) return adopt(read, result);
        if (!current(read) || !matching(page, paths)) return false;
        if (result.summary?.confirmed) adopt(read, result);
        return this.readHeaders(page).catch(() => false);
      });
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
      const { rows } = sets[page];
      if (
        stemsMissingFrom(rows, listed.samples).length ||
        stemsMissingFrom(listed.samples, rows).length
      )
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
        revisions[page] += 1;
        return active.promise;
      }
      const promise = reading(paths.raw_dir, async () => {
        for (let attempt = 0; attempt < 3; attempt++) {
          const read = beginRead(page, inputs(page));
          if (!read.paths.dll_dir) return false;
          const result = await request("/api/samples/read", read.paths);
          if (adopt(read, result)) return true;
          if (!matching(page, read.paths)) return false;
          await (saves.get(read.paths.raw_dir) || Promise.resolve()).catch(() => {});
        }
        return false;
      }).finally(() => {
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
        readErrors.delete(raw_dir);
        publish(pages);
      };
    },
    async completeJob(job, resumed = false) {
      const read = jobRead?.id === job.job_id ? jobRead.read : null;
      jobRead = null;
      if (read && job.status !== "succeeded")
        readErrors.set(read.paths.raw_dir, job.status === "failed" ? job.error : "");
      if (read) publish(pages);
      if (job.status !== "succeeded") return false;
      if (read) return adopt(read, job.result);
      const { page, input_paths } = job.result;
      if (resumed && inputs(page).raw_dir === input_paths.raw_dir) {
        if (inputs(page).dll_dir) await this.readHeaders(page);
        else await this.preview(page);
      }
      return false;
    },
    async edit(page, changes) {
      requireWritable();
      const set = sets[page];
      if (!set.rows.length) return;
      const edits = structuredClone(changes);
      const rowOf = new Map(set.rows.map((row) => [row.raw_stem, row]));
      for (const stem of unconfirmedStems(page))
        if (rowOf.has(stem))
          edits[stem] = { excluded: rowOf.get(stem).excluded, ...edits[stem] };
      for (const other of pages) {
        if (sets[other].rows === set.rows) revisions[other] += 1;
      }
      const read = captureRead(page);
      const rawDir = read.paths.raw_dir;
      return writeFolder(
        rawDir,
        () =>
          request("/api/samples/save", {
            ...read.paths,
            edits,
          }),
        (saved) => {
          if (!current(read)) return;
          folderChange = null;
          adoptAnnotations(read, saved.samples, saved.overview);
        },
      );
    },
  });
}
