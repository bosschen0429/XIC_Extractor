# XIC performance evidence

## Read the measurement

Start with the command and its output directory, not a recursive search for
timing files. For the [tissue runner](../../../../scripts/run_tissue_validation.py),
`validation_plan.json` describes intended commands and inputs, not success.
Alignment can write a final timing file even on failure. Check exit status.

| Question | Evidence | Limit |
| --- | --- | --- |
| How long did each command take? | `stage_timings.json` → `discovery` / `alignment`: `elapsed_seconds`, `returncode` | Written after each command, including failures. Check completion before comparing. A sum of commands is not a continuous whole-run clock. |
| Where did a completed stage spend time? | `timing/discovery.json` and `timing/alignment.json` with `schema_version: timing` | Recorder scope excludes work outside that recorder. |
| What is happening now? | Discovery uses its timing path while running; Alignment uses `timing/alignment.live.json`. Look for `schema_version: timing.live`, `heartbeat`, `recent_records` and dropped counts. | A live snapshot has bounded history. It can locate a stall or failure, not prove completion or rank a whole run. |

For standalone commands use the actual `--timing-output` and, where
supported, `--timing-live-output` paths. Check the payload, not just the
filename. A profiler, replay or locality counter describes only its own scope.

In a [completed recording](../../../../xic_extractor/execution/timing.py), choose the
[summary](../../../../xic_extractor/execution/timing_summary.py) that answers the question:

- `summaries.wall_coverage`: compare `run_wall_sec` with
  `unattributed_wall_sec`. A large gap is not time attributable to the
  largest named stage.
- `stage_summary`: totals describe cumulative work; maxima describe the
  worst observation. For nested wall spans, use `non_overlapping_stage_summary`
  for exclusive time and `nested_stage_summary` for child detail.
  A four-second parent containing a one-second child costs four seconds,
  not five. Caller-reported or concurrent worker durations are not
  exclusive wall time.
- `measurement_summary`: check scope, units, availability and reason. Look
  up `aggregation` (`sum`, `max`, `last`) in the corresponding
  `measurement_observations`, not the summary. Partial or unavailable
  counts are not measured zeroes. Fewer calls do not prove a speedup.

## Compare like with like

Compare only the conditions relevant to the claim. Isolate the intended
change and account for any other differences.

| Check | What needs to match |
| --- | --- |
| Workload | Method, preset, sample set, inputs, output level, stages and completion criteria. Use the recorded plan or matching replay capture; comparing the same RAW inputs does not require hashing whole files. |
| Producing state | Relevant code revisions and local edits, config, runtime, backend/DLL, dependencies, worker budget and cache state, except for the variable under test. |
| Measurement | Same start and end points, coverage, units and aggregation. State whether Discovery was reused, RAW acquisition was included, or only a stage was replayed. |
| Correctness | Compare the affected outputs, not just inputs: selected peaks, areas, identities, ordering, Matrix cells, review queue or public schema as applicable. For intended differences use the [Expected-Diff Contract](../../../../docs/agent/product-validation-contract.md#expected-diff-contract). |

Use byte parity for stable outputs or compare the protected values directly.
Check worker determinism, cache invalidation or replay reuse when those are
the change. A diagnostic sidecar or input hash is not product parity.

## Decide whether the difference is real

Use paired observations on the same samples or interleave repeated runs
under comparable conditions. Prefer a representative stage over another
full RAW run. A single wall time per side cannot characterize noise; do
not impose a universal repetition count, CV cutoff or percentage threshold.

If the sources disagree, check scope and aggregation before collecting more
data. If a smaller check already falsifies the claim, stop. A local gain does
not change an earlier end-to-end measurement or prove a different target
improved. Apply the [skill verdicts](../SKILL.md#report-the-decision).
