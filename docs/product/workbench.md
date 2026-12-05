# Workbench And Review

The local HTML Workbench is where users set up, run and review Targeted and
Untargeted analyses; XIC Inspector supplies its read-only evidence selection
and the shared review renderer. This
page owns what review may and may not mean. The
[Targeted guide](../user/targeted.md) and
[Untargeted guide](../user/untargeted.md) own operation, `--help` owns command
arguments, and the code and its tests own layout, views and interactions.

## Boundaries

- **One path.** The GUI and script CLIs call the same application and
  scientific owners, so the same effective request has the same scientific
  behavior; Workbench forms and local settings are not a second scientific
  owner.
- **Review does not change results.** Opening, filtering, loading curves,
  changing plot ranges or exporting never chooses peaks, integrates, changes
  counted detection or writes workbook or Matrix values; Inspector switches no
  candidate and builds no RT reselection table. Curve legends use the sample
  groups or roles recorded for the run. Only samples with neither can take a
  display group from the RAW folder's current annotations.
- **Downloads are what the run published.** Review never rebuilds the
  Targeted XLSX or Untargeted Matrix from Inspector data. An opened workbook
  or Matrix (including a curated Matrix) is bound by its SHA-256. A new read
  of a saved curve or its published value must belong to the opened Alignment
  attempt. If the source has changed, reopen it; a previously captured view
  still shows its original data.
- **Starting or cancelling a job does not withdraw a published result.**
  Its downloads remain available in the command reply just as in the next
  status update.
- **Analysis completion does not open a different result or save a draft.**
  Tabs share progress and published result cards. Open a new result explicitly
  to switch the shared Inspector source.
- **Review curves are not measurements.** Saved curves reproduce the run's
  processed signal. Alignment stores exact RT points once per sample and
  identical traces once per sample; Workbench reads the selected traces
  directly from the explanation file without unpacking a run or opening RAW.
  RAW reads for samples without a saved curve are new
  diagnostic views matched by file name, not checked against the analysed
  acquisition. A diagnostic RAW folder belongs to the opened result, not
  the workstation. Reopening unchanged evidence can keep a manually chosen
  folder; switching evidence cannot inherit it. A group-position curve for
  an empty sample selects and integrates nothing.
- **States stay distinct.** NULL, numeric zero, literal `ND`, a blank Targeted
  cell and unavailable curve evidence stay distinct in every table, legend and
  export; a missing curve is not zero signal, and review never infers an
  extraction stage from method evidence.
- **The explanation file explains.** `alignment_explanation.sqlite` records the
  decisions for review, curation and the records outside the Matrix. For a
  Workbench analysis it also carries the Matrix writer’s ordered row identities
  and run settings; the frozen calibration already contains the RT anchors. It
  authorizes no writer and proves no readiness, and a file whose schema differs
  is rejected, not upgraded.

## Why It Works This Way

- **Reading order starts with the minority outcome** of each Target: a rare
  counted result may be a wrong peak and a rare not-counted one a missed peak,
  while an outcome every sample shares is a batch fact. Only study samples
  enter that count; Blank, QC, STD and unassigned rows are expected to differ.
  For Untargeted the overview leads with the Matrix and its rows most samples
  quantify; a blank due to cross-row competition means no separate value
  for that sample, and ordinary missing values are not treated as abnormal.
  Before a curation is published, the open result's curation preview scopes
  the review, so its list is the Matrix the preview keeps; downloads stay
  what the run published. Sort orders and m/z search are not scientific scores
  or identity confirmation.
- **No recorded risk is not acceptance.** Ordinary MS1-only backfill is not
  a risk by itself; recorded competition names
  what the alternative would do, and an unselected alternative gets no
  published feature ID.
- **Feature review shows one RT: the raw apex.** Its trajectory plots each
  sample's raw apex RT against injection order, the coordinate grouping joins
  drifting rows on, beside an overlay centred on each curve's own raw apex.
  Batch calibration does not flatten one compound's own drift, so the slope is
  information, so the trajectory's range follows the row's own points; other
  rows at the same m/z appear only where they fall inside it. Results without
  injection order show only the overlay. An
  empty cell read from RAW has no apex and is centred on its read position.
  The overlay spans every recorded peak region; a curve without one does not
  widen it.
- **Neighbouring-row outliers only circle.** The trajectory circles samples
  whose calibrated apex lies far from their row's local median, draws them at
  their raw apex and labels them with sample and offset beside the point; the
  circle decides nothing.
- **Delta Mass review** has its own sample-local source, not an Alignment
  result; the [candidate review contract](discovery.md#read-only-candidate-review)
  owns the new-read versus saved-answer distinction.

## Desktop Constraints The Code Does Not State

- SVG references stay local to their mounted plot; a modal's
  tooltip belongs in the dialog's top layer, not the plot's stacking context.
- The loopback server closes a connection with an unread or unsupported body
  rather than parse its tail as the next request, consumes a bounded body
  before rejecting its headers to avoid a Windows reset during upload, and
  never acknowledges an undelivered completion.
- State-file reads and writes are serialized because an outstanding Windows
  read can deny replacement and concurrent read-modify-write can lose an edit;
  read-only previews do not hold that lock.
- A frozen release is verified only by its artifact build and smoke run;
  source tests cover the Python and resource contract.

See also [Targeted workbook](targeted-workbook.md) ·
[Quant Matrix](quant-matrix.md) · [Matrix Curation](matrix-curation.md) ·
[Dependency direction](../architecture/dependency-direction.md)
