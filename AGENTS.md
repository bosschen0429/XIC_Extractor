# XIC Extractor Agent Contract

## Evidence for the decision

- **One sample or XIC:** start with its settings and original data. ND or
  rejection is a program decision, not proof of absent signal. Stop when the
  data answer the question. Trace code or widen validation only for a concrete
  contradiction or a requested fix.
- **Competing methods:** test what would distinguish them on the same inputs.
  Compare with current behavior, but use an [independent oracle](docs/agent/testing.md)
  for correctness. If the data cannot decide, say which claim remains open.
- **Validation scope:** reuse valid inputs and results. Require a stage, input
  or environment only when it affects the answer or its validity. Run 85RAW
  only on explicit request.

## Task references

Use the rows that apply to the task, not the table as a checklist.

| Task | Read |
| --- | --- |
| Python, worktree setup, RAW/DLL, validation scale, replay captures | [Local execution](docs/agent/local-execution.md): use this checkout's runner. Run artifacts go in ignored `output/`; large recomputable files go in [`output/<purpose>/work/`](docs/project-layout.md#working-files), deleted before the task ends. Replay only captures matching current upstream code; use the [8RAW runner](docs/agent/local-execution.md#validation-scale) for uncovered cases. |
| Product terminology, rules, or explaining an algorithm mechanism | [`domain-glossary.md`](docs/product/domain-glossary.md) and [`docs/product/README.md`](docs/product/README.md). Lead explanations with a real case (e.g. [RT drift](docs/product/rt-drift.md)). |
| Scientific decision, readiness claim, public contract or persisted labels | [Validation contract](docs/agent/product-validation-contract.md) and [Writer Authority](docs/product/quant-matrix.md#writer-authority). Use [evidence labels](docs/agent/product-validation-contract.md#evidence-labels). For persisted display labels (`result_labels.py`), check saved-file compatibility and run [label contract tests](docs/agent/testing.md#local-pytest). |
| Choosing, adding or running tests; UI demonstration | [`testing.md`](docs/agent/testing.md): locally, run the test files that can show this change; CI runs the full suite. |
| Code ownership, callers, dependencies and imports | [Module ownership](docs/architecture/module-ownership.md) and [`dependency-direction.md`](docs/architecture/dependency-direction.md). Use Codebase Memory (CBM) for relationships once its index matches this checkout; verify exact text and absence against current source. |
| Scheduling, workers, pools or timing | [`runtime-execution.md`](docs/architecture/runtime-execution.md) |
| Bottlenecks, timing, RAW/XIC locality, worker cost or speedups | [`xic-performance-diagnosis`](.codex/skills/xic-performance-diagnosis/SKILL.md). For output parity alone, use the [regression checks](docs/agent/testing.md) without a benchmark. |
| Workbench/Inspector backend: job replies, review sources and downloads | [Workbench contract](docs/product/inputs-and-review.md#boundaries) and [loopback HTTP harness](tests/workbench_http.py) |
| UI layout, information hierarchy, interactions, wording, styling or theme roles | [`ui-design.md`](docs/ui-design.md): charts and tables lead, text supports. Capture the current screen on real data before the first edit and read it as its user would. Its guide lists the judgements it serves, like the [result review](docs/user/targeted.md#看結果). |
| Writing user guides (`docs/user/`, `README.md`) | Show what to choose, do or check in the results, like [Targeted review](docs/user/targeted.md#看結果). Use [real screenshots](docs/user/assets/README.md) verified against current behavior and follow [UI design](docs/ui-design.md). Keep model internals in [product docs](docs/product/README.md). |
| Issue scope, PR/merge, docs/skills/hooks, scripts and diagnostics | [Delivery](docs/agent/delivery.md) (merge needs [acceptance evidence](docs/agent/delivery.md#acceptance-review) and green CI on final remote SHA); [`INDEX.md`](tools/diagnostics/INDEX.md) for tools; [`diagnostic-ledger.md`](docs/agent/diagnostic-ledger.md) before repeating evidence. |
| GitHub issues and triage labels | [Issue tracker](docs/agent/issue-tracker.md) |
| File placement, tracking, where a document belongs | [`project-layout.md`](docs/project-layout.md) |

## When changing XIC

- [One concept, one representation, one source](docs/architecture/core-model.md),
  including UI, saved labels and guides. Identify the concept before adding a
  class, column, label or value. [Switch consumers and remove what is replaced](docs/architecture/core-model.md#change-locality)
  in the same change; avoid unrelated features, abstractions and defenses.
- Keep math and alignment on in-memory domain models. RAW/DLL I/O,
  multiprocessing, byte hashing and output formatting belong outside them.
- For batches, prepare shared inputs once and measure call counts before
  scaling. Recheck at boundaries where inputs or results can change.
- Describe current behavior and non-obvious constraints in code, tests and
  docs. Keep history in Git and PRs. Name modules for capabilities, not
  versions, tickets or phases.
