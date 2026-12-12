---
name: xic-performance-diagnosis
description: Diagnose XIC bottlenecks, timing regressions, RAW/XIC locality or worker costs, and evaluate proposed speedups. Skip output-parity checks with no performance question.
---

# XIC Performance Diagnosis

Start with the decision: where time went, whether a change is worth trying,
or whether a measured improvement should be accepted. Reuse evidence that
still covers the same workload and code. No separate report is required
before editing.

## Use the smallest relevant measurement

- **No baseline:** identify what must be timed. Check the [diagnostic ledger](../../../docs/agent/diagnostic-ledger.md)
  and [existing tools](../../../tools/diagnostics/INDEX.md) before adding a probe.
- **One run:** locate the bottleneck using [the recorded timing fields](references/xic-performance-artifact-contract.md#read-the-measurement).
  Report its scope and supporting time or call counts. A bottleneck is not a speedup.
- **Candidate vs baseline:** choose a correctness check and decision metric,
  then [verify comparability](references/xic-performance-artifact-contract.md#compare-like-with-like).
  Explain what work changed, the measured difference and observed noise.
  For successive optimizations, measure against the accepted cumulative
  baseline, including an operator-selected validated prototype.

If evidence is missing, close only the gap that could change the decision.
[Replay the affected stage](../../../docs/agent/local-execution.md#replay-only-the-stage-you-changed)
when it covers the claim. Follow [validation scale](../../../docs/agent/local-execution.md#validation-scale)
for RAW work. A replay cannot establish end-to-end time.

## Report the decision

Give the verdict, artifact locations and decisive evidence. State any
remaining uncertainty and the smallest observation that would resolve it.

| Verdict | What the evidence supports |
| --- | --- |
| `baseline_needed` | No trustworthy timing for the requested scope. |
| `diagnosis_ready` | The bottleneck question is answered. |
| `optimization_ready` | Evidence supports trying a specific change. |
| `inconclusive` | Comparability, timing stability or correctness evidence is insufficient. |
| `rejected` | Correctness failed, or a comparable change regressed or did not beat observed noise. |
| `optimized` | Comparable evidence beats observed noise on the target metric and correctness passes. |

Accept only `optimized`. For a rejection, roll back only the unaccepted
change and only when authorized; preserve unrelated work. A read-only
diagnosis does not authorize edits.

Keep performance separate from [scientific evidence](../../../docs/agent/product-validation-contract.md#evidence-labels)
and [writer authority](../../../docs/product/quant-matrix.md#writer-authority).
Update the ledger only when a durable finding changes or prevents a repeat.
