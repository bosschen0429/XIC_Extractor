# tools/diagnostics/ — Diagnostic Tool Index

Each maintained diagnostic is a runnable module in this directory; its module
docstring owns its purpose, inputs, outputs and authority. List all current
entry points and their summaries with:

    .venv\Scripts\python.exe -m tools.diagnostics

Read a tool's docstring or `--help` before creating a new one. Adding or
retiring diagnostics follows [Diagnostic boundaries](../../docs/agent/delivery.md#diagnostic-boundaries).
For normal user/CLI workflows (extraction, discovery, alignment, curation,
exclusion lists), see [CLI guide](../../docs/development/command-line.md) or
[user guides](../../docs/user/README.md).

## Common Diagnostic & Replay Entry Points

| Task | Entry |
| --- | --- |
| Compare published outputs of two runs (Targeted, Discovery/Alignment, Delta Mass, DDA exclusion, Curation) | `tools.diagnostics.compare_run_outputs`（standalone workbooks: `tools.diagnostics.compare_workbooks`） |
| Inspect a completed Alignment run's explanation DB (read-only) | `tools.diagnostics.explain_cid_nl_run` |
| Review Delta Mass candidates and optional peak-scoped NL intersections | `tools.diagnostics.delta_mass_review` |
| Query saved Discovery candidates or compare two saved `members.tsv` tables without RAW | `tools.diagnostics.grouping_experiment`（`query` / `compare`） |
| Screen neutral-loss adducts in a saved Discovery injection | `tools.diagnostics.nl_adduct_count` |
| Score one peak quantified in several Matrix rows | `tools.diagnostics.duplicate_quantification` |
| Run Targeted real-data validation, manual-2RAW calibration, reference checks or parallel benchmarks | `tools.diagnostics.targeted_validation` · `targeted_manual_validation` · `check_reference_consistency` · `targeted_parallel_benchmark` |
| Build read-only RAW injection chronology | `tools.diagnostics.build_injection_timeline` |
| Check unused production symbols | `tools.diagnostics.production_reachability_census` |
| Replay one Alignment stage (`regroup`, `backfill`, `pair-batches`, `matrix`) or `--stop-after grouping` | `scripts.run_alignment`（[capture & replay rules](../../docs/agent/local-execution.md#replay-only-the-stage-you-changed)） |
| Run 8RAW / 85RAW tissue validation | `scripts.run_tissue_validation`（[validation scale](../../docs/agent/local-execution.md#validation-scale)） |
| Build a solvent-blank background library | `scripts.extract_blank_library` |
