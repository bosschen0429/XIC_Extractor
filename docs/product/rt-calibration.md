# Retention Time Calibration

Retention Time (RT) calibration places every injection on a common RT
coordinate frame so cross-sample correspondence, Backfill forecasting and
review can compare observations across runs. It models run-to-run retention
drift, not compound identification. The code and its tests own the fits,
thresholds, voting rules and output columns; this page keeps the boundaries,
reasons, evidence and limits. [Alignment](alignment.md) describes how grouping
consumes the frame.

## Boundaries

- **Frozen once.** Each batch gets one frozen map from fixed bootstrap anchors;
  final regrouping and Backfill never feed their results back into it, and
  replay refits only from the same retained anchors.
- **Measured anchors only.** Missing ISTDs, predicted coordinates and Backfill
  observations are never imputed as anchors; anchor quorums qualify anchors,
  not features.
- **Display changes nothing.** Replayed coordinates change display, not
  measured signal, area, grouping or quantification; display alignment cannot
  repair grouping built without the intended ISTD input.
- **Batches stay apart.** A declared batch aligns alone; pairing relates
  finished Matrix groups and never changes a batch's membership. There is no
  cross-batch Backfill.
- **Calibration is not identity.** Unsupported calibration is not measured zero
  drift; a fitted ISTD residual does not reselect that standard's peak.

## Why It Works This Way

- **Removing a peak only after grouping is not equivalent** to excluding it
  from anchors: it may have set a channel center or changed which bootstrap
  bands formed. Final rows and coefficients are therefore inferred on the full
  population.
- **The map carries what an injection adds, not a compound's trend.** Each
  anchor's own trend along injection order is removed before the fit, and an
  anchor that leaves its own trend by the drift model's sample-shift spread
  calibrates nothing. Fitting every injection's curve to raw anchors made
  neighbouring compounds with different trends pull one curve apart: on
  85RAW, with about ten distinct anchor compounds per injection, dropping a
  few single-position anchors moved the map by more than 12 s in 46 of 85
  injections, and 1 after the change. With simulated isomers (each
  mass-unique compound copied 0.4 min later, its elution family withheld from
  every fit) wrong members fell from 4.5% to 2.7% and missed members from
  16.3% to 14.2%; fitting no curve at all was worse than either (5.8% and
  18.6%). The oil batch, which barely drifts along injection order, showed no
  difference. One drifting batch is the whole evidence for the gain. Without
  injection order no trend is known and the reference is the cohort median.
  The same holds for an anchor measured in fewer than twenty ordered
  injections, the number a row needs before it can vote a sample shift: the
  drift model cannot yet take the trend over, and on 8RAW removing it left
  227 rows with at least 7 of 8 samples where the map alone gives 305.
- **A displaced injection is placed before pairing.** A column still warm
  from the previous method moved one oil QC by more than a minute (#1417):
  its anchors paired with neighbouring compounds and outvoted its standards.
  When at least two measured standards sit farther from the same standards
  in the surrounding injections than bootstrap bands link, bootstrap linking
  reads that injection's peaks at the position its standards imply. In the
  full oil run that QC's missing cells in rows with at least 40 of 44 samples
  fell from 278 of 693 to 45 of 698.
- **Eight positions** is a conservative application support floor per
  injection, not a universal LOESS theorem; local support, degree, bandwidth
  and sampling density still matter
  ([Cleveland (1979)](https://doi.org/10.1080/01621459.1979.10481038),
  [NIST LOESS guidance](https://www.itl.nist.gov/div898/handbook/pmd/section1/pmd144.htm)).
  A deficient fit is unavailable rather than replaced by a two-point line.
- **Folds are merged locally.** In 85RAW two Tumor injections folded at one
  pair 0.04 min apart, where the offset drops from about +40 s to about 0 s.
- **ISTDs are bounded landmarks.** Large or order-conflicting standard
  residuals stay visible rather than forcing the curve through every standard;
  the bound limits influence and is not a confidence interval.
- **Graded queries** let Backfill forecast outside the strong fit while
  keeping order and a unique inverse; a weak answer is a forecast, not
  extended strong support.
- **Under-equilibrated injections.** After a short method (a 15 min Blank or
  an 8 min SDOLEK) the next injection's early compounds elute early (#786):
  shift = A × g(RT). The map absorbs it only from about 9 min, where anchors
  exist, so early peaks kept shifts of up to two minutes and fell out of their
  bands. g was measured on the 60 min dna_dr gradient; another gradient needs
  it measured again, and single compounds at 4–7 min spread from 1.2 to 3.1
  times A. Band linking reads the correction, and so does Backfill when it
  forecasts a missing cell there; the forecast is then labelled an estimate
  and is otherwise computed as any other. A large shift folds the earliest
  gradient: on 85RAW seven of the eight affected injections show several
  elution times at one observed RT between about 2.5 and 2.9 min, where a
  forecast and its read-back differed by up to 95 s. Backfill is answered by
  the injection's own map there.
- **Batch pairing windows** follow the ISTD leave-one-out error, so a region
  the ISTDs measure well keeps a narrow window; the multiplier 2 and 0.2 min
  floor were fixed before results were read.

## Limits

- A correspondence calibrates nothing when it leaves its own order trend by a
  robust spread of 8 s, and that spread is measured before the injection's
  own shift is known. A batch whose injections each move every compound by
  that much would lose every correspondence and with them its map: synthetic
  injections jittering by 10 s kept none of 12. On 85RAW and oil the shared
  shift between injections has a robust spread of 1.2 s and about 0 s.
  Subtracting what RT-neighbouring correspondences share before measuring the
  spread removes the failure but scored worse on 85RAW (simulated isomers
  0.4 min apart: missed 13.8% to 15.7% on 15 elution positions), because
  neighbours there share shifts that other compounds at that RT do not.
- Batch maps extrapolate from the endpoint, and leave-one-out errors measure
  only between ISTDs: drift bending beyond the outermost ISTD is invisible, so
  the method needs ISTDs at both ends of the gradient or nonlinear drift there
  can pair a feature with a neighboring same-channel feature.
- Graded-query support facts are descriptive, not probabilities or bounds on
  true error.

## Drift beyond the map

The user guide's [RT 漂移模型](../user/rt-drift.md) page explains this section
with figures; keep it consistent when the model changes.

The general map moves every compound at one RT together by what that injection
adds. Compounds also follow the batch along injection order, each by its own
amount: after general calibration,

> RT(c, s) = center(c) + a(c) × B(s) + b(c) × M(s) + error

- **Batch state B** is the batch's slow chromatographic change along injection
  order. Pooled QC, a fixed matrix, carries it alone.
- **Sample shift M** is each sample's own retention offset, felt only by some
  compounds (a matrix effect is the likely cause; tissue type explains little of
  it, so it is measured per sample).
- **a, b** are one group's two coefficients; a compound that neither follows
  the batch nor a sample's shift has both near zero.

B and M are frozen once, after the general fit and before final grouping, from
method channels' only direct-supported peaks, so compounds that drift too far
to link before calibration still contribute; channels measure drift only and do
not anchor the general map. A channel is a mass and a neutral loss, not a
compound, so only one measured in the calibration anchors' share of its cohort
is a drift anchor: where few injections hold it, each one's single peak can be
a different compound and their RT difference would read as a sample shift. In
the oil batch (twelve sample classes, three injections each) 45 of 54 drift
anchors were such channels and gave one pooled QC a shift of 682 s; on 85RAW
the requirement left 33 of 115 anchors and lowered simulated-isomer errors
(wrong 2.7% to 2.2%, missed 14.2% to 13.1% at 0.4 min). Unknown M is not zero, and the zero of M is
arbitrary because a constant is absorbed by the group center. Shapes are
frozen per drift anchor rather than as one batch-wide curve because early and
late RT drift differently. No group fits a free curve during grouping, and
Backfill reads the accepted band's coefficients without refitting them.
Observed RT, peak boundaries and area are unchanged.

Known limits: without pooled QC, M is measured against the samples' running
trend, so injecting samples in tissue blocks mixes time and tissue. A
non-anchor drifting compound near the RT boundary between two shape types can
borrow the wrong shape; isomers in different injection segments can be
explained by a segment-aligned M only when the shift within each segment does
not contradict it. A seed's coefficients come only from seed members: a seed
holding two lines in some injections cannot merge with the rest of either, and
an earlier seed can take peaks a later seed's fit would have joined. A
compound whose shift alternates regularly between consecutive injections is
followed by the running median and is not recognised as leaving its trend.
