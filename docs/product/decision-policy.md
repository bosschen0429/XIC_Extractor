# Decision Policy

A cell decision answers what the evidence supports for one cell: a measured
value or a [typed no-write reason](#no-write-reasons). It does not decide
whether the Targeted batch will report that value or count it as a detection.
Selection rules live with their owners:
[Targeted selection](targeted-selection.md), [Backfill](backfill.md),
[Alignment](alignment.md) and the [Quant Matrix](quant-matrix.md).

## Writer Authority

| Output | Who decides what appears? | What the writer receives |
| --- | --- | --- |
| Untargeted Matrix | The shared cell decision selects the value or no-write reason. The Matrix projection places those decisions in group-by-sample rows. | Projected Matrix rows, not candidate measurements to choose from. |
| Targeted workbook | The Targeted batch report decides what to report and count once the measurements for the targets and their paired ISTDs are known. | The same completed report the Workbench summary reads. |

**Off the paired ISTD position means `ND`.** When a counted [paired ISTD](targeted-selection.md#paired-istd-identity)
establishes the position and the analyte peak falls outside it, the Targeted
report must withhold the peak, even if the analyte has its own neutral-loss
evidence. The workbook shows `RT = ND`, `Area = ND` and `Counted Detection = FALSE`.
The diagnostic event retains the measured RT and area; neither is a reported
value. This is not the case of a reportable area that does not count as a
detection, nor a [failure to quantify the signal](#targeted-quantitative-support).
Neither the writer nor Inspector may reintegrate, substitute a different peak
or turn a no-write into an area.

The Targeted workbook and the Untargeted Matrix are published only by their
workflow writers; Targeted and Untargeted keep their own writers. Output is
published only after the write completed; a failed write leaves the previous
output in place.

Evidence providers, candidate rows, write-ready labels, quality blockers,
sidecars, replays, review packets, galleries and diagnostics can explain or
gate a decision, but none grants writer authority. A new writer path needs its
own contract, expected diff and focused tests under the
[Expected-Diff Contract](../agent/product-validation-contract.md#expected-diff-contract).

## No-Write Reasons

A cell decision either selects a value or returns one typed no-write reason.
The closed set is:

| Reason | Meaning |
| --- | --- |
| `not_searched` | No search ran for this cell |
| `searched_no_observation` | A completed search found no usable peak at this row's position |
| `unresolved` | No separate value: a related peak has support in another group, or another row had priority for the competing signal |
| `not_quantifiable` | An observed peak cannot support a reliable quantity (below) |
| `unavailable` | The evaluation was technically unsupported or failed |

Human-facing text is rendered from these typed facts and is never parsed back
into scientific logic. Failure, ambiguity or missing positive evidence never
serializes as chemical absence, zero or a selected value.

## Targeted quantitative support

For a Target cell, an observed integral is not automatically fit for numeric
publication. The cell decision returns `not_quantifiable` when all three hold:
the retained signal quality reports low S/N, fewer than half of the selected
raw XIC scans are nonzero, and no continuous run contains at least half of
those nonzero scans.

- Low S/N alone, sparse outer flanks around a continuous body, or missing
  quality metadata do not establish this combined failure. These majority
  conditions are an operational support policy, not a calibrated LOD/LOQ or
  chemical-absence claim.
- The selected integration, original trace and method evidence stay retained.
  NL or an ISTD identity cannot override inadequate MS1 support.
- The rule applies only to Target decisions. The writer renders it as blank
  numeric cells with the `不足以定量` label, not zero or ND, without
  re-evaluating the signal.
