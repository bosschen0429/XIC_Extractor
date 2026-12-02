# Module Ownership

Which package or module owns a behavior. Model fields, exports and
construction sites are in source; query CBM before moving an owner rather than
expanding these tables.

## Packages

| Surface | Owns | Does not own |
| --- | --- | --- |
| `configuration/` | settings, target/config loading, validation, typed runtime settings | extraction or rendering |
| `applications/targeted/` | admits the request, checks acquired rows against its RAW samples and targets, and [publishes the completed workbook](../../xic_extractor/applications/targeted/output_boundary.py) | deciding which area to report, reading spectra or formatting the workbook |
| `applications/untargeted/` | complete method routing, frozen run inputs, Discovery-to-Matrix CID-NL composition or Delta Mass diagnostics, stage outputs and cancellation; Alignment from existing Discovery remains a separate intent | grouping, cell decisions, a second runtime owner or writer algorithm |
| `discovery/` | candidate discovery, seed generation, workflow-neutral discovery facts and the published Discovery file | matrix decisions or target-list policy |
| `execution/` | generic attempt lifecycle, scheduling, workers, cancellation, cleanup, result storage and runtime metrics | method-specific science, subject splitting, or writer authority |
| `extraction/` | resolves Targeted samples and injection order, acquires peak evidence, and projects measured targets into the batch report | job lifecycle, workbook publication or shared cell decisions |
| `untargeted_execution/` | retained Untargeted planning, partition execution and private result lifetime | Targeted policy, application composition, Matrix writing or a second runtime owner |
| `peak_detection/` | physical observations, hypotheses, resolvers, boundaries, integration, evidence composition | cross-sample grouping, workflow policy, or writers |
| `alignment/` | cross-sample grouping, Backfill and Alignment adapters | a second runtime owner, transport authority, or reading Targeted acquisition results |
| `output/` | schema rendering and the Targeted product result model; `output/alignment/` writes Matrix artifacts | evidence recomputation, application store lifetime or RAW access |
| `alignment_explanation/` | shared SQLite format, retention codecs, atomic publication and completed-evidence queries | scientific decisions, RAW acquisition, or Inspector presentation policy |
| `exclusion_list/` | blank background ions, target-safe row selection and import CSVs for DDA exclusion lists | Untargeted discovery, the background library used by Discovery, or instrument method files |
| `diagnostics/` | reusable diagnostics and method-specific projections of completed facts | published product artifacts, CLI parsing, production mutation, or domain recomputation |
| `xic_inspector/` | read-only review API, source adapters, selection and the shared review renderer | RAW acquisition, scientific recomputation, identity/Matrix decisions, or write authority |
| `xic_workbench/` | HTML interaction, local transport, jobs, downloads and [review-session RAW reads](#raw-acquisition) | choosing reportable values or declaring which files a run published |
| `scripts/` | command-line entry points and repository maintenance | a second implementation of application decisions |
| root facades | current public compatibility and thin orchestration | new implementation detail |

**Which Untargeted stages run?** [`UntargetedAnalysis`](../../xic_extractor/applications/untargeted/full_analysis.py)
routes a `FullAnalysisRequest`; Workbench only adapts the request and presents
the result. The CID-NL route sends Discovery to Alignment/Backfill and produces
a Matrix. Delta Mass produces diagnostics instead. For the dR composite, CID-NL
Discovery produces the batch's `discovery.sqlite`; Delta Mass reads its dR
peaks. The downloadable candidate table is an output, not the handoff.

**Which Alignment files are downloadable?** The [Alignment publisher](../../xic_extractor/applications/untargeted/publication.py)
returns committed product paths, including the multi-batch correspondence table
when written. Workbench displays those paths; it does not infer them from
filenames. Files saved only to replay the Matrix stage are not downloads.

## Cross-Cutting Modules

| Cross-cutting owner | Responsibility |
| --- | --- |
| `sample_metadata.py` | sample metadata parsing, RAW mapping and role inference; a run's samples are `SampleMetadata` rows |
| `matrix_curation/` | post-Alignment curation over a published Matrix and its export; never Alignment decisions or normalization |
| [`EvidenceLocator`](../../xic_extractor/evidence_artifacts.py) | tells a reader where the explanation and Matrix are and which attempt to expect; it does not certify their contents |
| `processing_identity.py` | RAW source fingerprints checked at file handoffs |
| `acquisition_contract.py` | capability-bound acquisition batches and call/point facts |

**Does this explanation belong to this Matrix?** Publication records the Matrix
SHA-256 in run metadata and in the explanation when written. When opening the
explanation, [Inspector](../../xic_inspector/api.py) hashes the Matrix it actually
opened. [`require_matrix_binding`](../../xic_extractor/alignment_explanation/storage.py)
compares that digest with the explanation and checks the attempt ID when supplied.
Matching filenames alone do not establish either fact.

## Method Modules

CID-NL interpretation lives in explicit method modules: tag/composition and mass
envelopes for grouping, revisit eligibility and assessment-to-cell evidence.
Shared grouping keeps physical mass/RT/shape and sample uniqueness; shared cell
composition keeps exact sample/group lineage. Shared inference does not select
a method or read method reason strings; the
`grouping-and-cell-consume-method-answers` import contract keeps the method
modules out of shared grouping and cell closure. The CID-NL cell record (`CellObservation`) answers its own
evidence state, which shared closure consumes. These are in-memory seams, not a
registry: another method needs its own evidence adapter. A revisit does not reopen grouping, and a scheduling
partition is never a feature boundary.

## Configuration

| Owner | Responsibility |
| --- | --- |
| `configuration.target_list_files` | strict Targeted target-list XLSX exchange |
| `configuration.workspace_state` | local JSON application, batch and target persistence |
| `configuration.delta_mass` | shared pure pattern settings and bound Discovery strategy |
| `configuration.targeted_identification` | named all/any condition intake and quantitation-relative Delta Mass conversion |

Targeted acquisition reuses Discovery's matcher and CID-NL evaluation on the
same physical candidates; only method-admitted candidates enter completion, and
`evidence.targeted_identification` keeps clause answers for output and Inspector.
`prepare_targeted_config` keeps admitted settings and Targets in memory and
copies any supplied injection-order input for the run. The manual diagnostic
reads its supplied target tables directly. Public examples are read-only
resources in `configuration/data/`.

## RAW Acquisition

- `raw_reader` loads the Thermo DLL, opens and closes native handles, and
  copies RAW/SLD facts into Python values. Its caller controls how long to
  keep a handle open; only the adapter calls the DLL.
- `raw_source_binding` verifies file revisions at admission, cache replay and
  before/after vendor opening; it does not interpret spectra.
- `raw_sequence` resolves analysis membership and chronology from adapter facts.
- `raw_mass_recalibration` owns in-memory restoration decisions and arithmetic;
  it is not implemented by a facade.

| When a user opens a curve | Who supplies the trace? | Who owns the RAW handle lifetime? |
| --- | --- | --- |
| Targeted workbook | The workbook supplies saved facts/settings. [`acquisition.review_xics`](../../xic_extractor/acquisition/review_xics.py) prepares full XICs and near-ISTD diagnostics; [`xic_inspector.targeted_curves`](../../xic_inspector/targeted_curves.py) builds the display bundle. | The acquisition reader opens each sample with `raw_reader` and closes it after reading the requested targets. |
| Untargeted Alignment | [`xic_workbench.review_curves`](../../xic_workbench/review_curves.py) uses saved curves when available; for missing traces or a same-m/z diagnostic view it reads RAW windows using the run's settings. | The [Workbench review workspace](../../xic_workbench/workspace.py) keeps handles across window reads and closes them when it replaces or closes the opened result. |

Neither review path reselects a peak or writes back an area. Targeted near-ISTD
diagnostics use the saved ISTD RT, not the formal method's reference-RT adjustment.

## Evidence And Decisions

Evidence providers enter through `EvidenceVector`, `PeakHypothesis`, model
selection and `AuditTrail` before any Matrix change; activation rules are in
[`product-validation-contract.md`](../agent/product-validation-contract.md).

- `peak_detection.evidence_semantics` is role-neutral and shared by candidate
  selection, product projection and Alignment, so changes there reach both
  paths.
- To change what a cell can quantify, start at the shared [cell decision](../../xic_extractor/alignment/cell_decision/owner.py).
  To change whether Targeted reports or counts that measurement, start at
  [`targeted_product_projection`](../../xic_extractor/extraction/targeted_product_projection.py)
  for role and paired-ISTD rules, and [`targeted_report`](../../xic_extractor/extraction/targeted_report.py)
  for their application across the batch. The writer consumes the report;
  it does not make either decision ([Writer Authority](../product/decision-policy.md#writer-authority)).
- Targeted chooses a physical segment with `TargetedBatchContext.select`.
  `TargetedCandidateAssessment.score_selected_segment` scores the measurable
  candidates but keeps that chosen segment; the standalone evidence ranking
  does not choose the reported peak.
- Targeted selection consumes the selected physical answer from
  `physical_peak_candidate_adapter.answer_selected_physical_candidate`, which owns
  candidate-to-segment binding and reuse of prepared evaluations.
  `candidate_scoring` owns evidence scoring and score summaries.

## Workbench Client Modules

Workbench's [Analysis Session](../../xic_workbench/assets/analysis_session.js)
owns client-side job commands, response ordering, observation lifetime,
connection status and once-only completion delivery. Its consumers submit
intentions and read immutable snapshots; rendering does not advance lifecycle.
`analysis_jobs.js` composes that Module with application-setting adoption and
presentation. [Sample metadata](../../xic_workbench/assets/analysis_sample_metadata.js)
owns sample rows, read recency, cross-flow sharing and ordered folder-scoped
edits. Consumers read immutable page snapshots and submit
only the changed fields by RAW stem, which the server applies to the folder's
latest confirmed annotations. Reopening a page reads the folder, not the
last listing job. RAW header facts are cached by file identity, not with edits.
Within one Workbench page, metadata writes and Analysis jobs exclude one
another so sequence-import jobs cannot overlap those writes.
Ending Analysis observation does not cancel the server job; execution and
publication authority remain with their Python owners.

The [Curation Session](../../xic_workbench/assets/analysis_curation_session.js) owns
the source and step draft, debounced single-flight reads, and preview-backed
export admission. A draft edit retires its previous preview immediately; export
rechecks that draft after saving preferences. The view renders snapshots and
submits intentions, without request equality checks or lifecycle timers.
The server binds export to the retained evaluation that produced the preview;
the browser cannot submit a replacement set of curation decisions. Curation
calculations and publication remain with their Python owners.

For saved-result and curve review, see the decision on
[late review responses](../adr/0010-reject-stale-workbench-review-responses.md).
