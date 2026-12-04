# Alignment

Alignment uses sample-local peak observations and cross-sample evidence to
decide which observations align into the same Feature, which must stay
separate, and which stay unresolved. This is a cross-sample correspondence
problem, not compound identification: the same method signal, nearby m/z or
RT, and similar local shapes can support comparison, but none alone proves
identity. The code and its tests own the link radius, costs, merge rules and
thresholds; this page keeps the principles, reasons, evidence and limits.

## Terms

| Term | Meaning in this document |
| --- | --- |
| owner | An established sample-local peak observation carrying a physical peak and local method evidence. It is the object being aligned, not a guarantee that cross-sample correspondence is correct. |
| Feature | A set of cross-sample observations accepted on the basis of evidence. A group in the code carries its members and decision results; it does not denote a separate scientific entity. |
| band | Peak hypotheses linked along injection order, with at most one per injection. Missing RTs can be estimated from its members; an estimate is not another observation. |

A method subject is an acquisition or evaluation question, not a Feature
boundary, and a fixed Target output row is not a cross-sample Feature.

## Boundaries

- A group is identified by its members, at most one per canonical sample;
  distinguishable peaks in one sample cannot share a band.
- Disposition and output inclusion are separate decisions. Observation-only
  members can bridge a band but cannot establish it, and low support alone is
  not rejection.
- `feature_id` is not identity. Neither label, row order, sample stem, display
  coordinate nor area is an identity basis, and none carries identity across
  reports or processing requests.
- Groups never collapse into one product row except through
  [band consolidation](#join-groups-and-consolidate-split-bands).
- Initial members stay fixed during Backfill; only CrossSample can admit a
  missing-sample member and record its lineage.
- Cross-sample membership is not same-peak proof, and a legacy `family` is not
  a same-peak or chemical-identity claim.

## Method principles

### Unconnected and distinct

Interpretation distinguishes four evidential meanings, without a program state
for each: (1) enough support to accept a correspondence; (2) explicit evidence
of incompatibility, requiring separation; (3) not compared, or too little data
to connect; (4) competing or conflicting correspondences, unresolved.

Failure to find a difference does not establish sameness; failure to find
support does not establish distinctness. RT distance alone proves neither
identity nor incompatibility, and lying outside the search scope does not rule
a candidate out.

### Jointly consistent correspondences

A Feature's observational unit is at most one accepted physical peak per
sample. Repackaging the same observation adds no support, and arbitrarily
picking a candidate does not resolve competition. If A ↔ B, A ↔ C's early
peak, and B ↔ C's late peak are accepted, but C's early and late peaks cannot
be one observation, these correspondences cannot all hold.

The conflict does not say which link is wrong: a local peak is observed,
a cross-sample link is inferred. When evidence rules out a correspondence,
withdraw it and the conclusions that depend on it; otherwise keep the
uncertainty in the decision facts without rejecting the whole class of
evidence. A selected configuration does not erase its reasonable alternatives.
Local maxima, partitioned segments and independently acceptable physical peaks
are not interchangeable as evidence of distinctness.

### Backfill versus correspondence

Predicting a position, finding a peak, admitting it to the Feature and writing
a value are separate questions: a predicted position grants no membership or
method support, and a found peak no writable value
([Backfill](backfill.md)).

## Why It Works This Way

- **An intersection subject needs two injections with every loss.** A row is
  established by two directly supported peaks, and under intersection a peak
  is direct only when the events located on Discovery peaks give it every
  loss; a loss found by relinking never activates a row. A subject where
  fewer than two injections reach every loss, counting Discovery peaks within
  three method windows, is excluded as `composite_requirement_not_supported`
  before any RAW is read; such a subject could only ever be archived.
- **Linking in calibrated RT, nearest first.** Injections are counted by
  their position in the batch, so an injection outside the batch does not
  widen a gap, and missing injection order invents no links. Competitions are
  member facts that keep the measured alternate; no displayed ID decides a
  tie.
- **A shift two same-mass pairs share is linked first.** Peaks of one mass
  around one RT keep their elution order and spacing between injections,
  whatever moves them. Nearest-first alone loses that: when a compound steps
  by about half the distance to a same-mass neighbour, or drifts that distance
  within the eight injections a link may span, its peak is as near to the
  neighbour's earlier peak as to its own. A link implies a shift between its
  two injections; when the same shift (within 0.08 min) also joins another
  pair of their same-mass peaks within 0.8 min, the link is made before every
  link without such a pair. A peak within 0.08 min of either end is the same
  evidence, not a second pair, and counting pairs instead of asking for one
  made crowded channels worse. A mass with one peak in every injection links
  as before; 15% of the peaks of 85RAW and of oil have a same-mass neighbour
  within 0.8 min. The evidence is simulated isomers on 85RAW: every
  mass-unique compound copied 0.2 or 0.4 min later. With the scored
  compound's elution family withheld from every model, missed members fell
  from 11.6% to 4.4% and wrong members from 2.4% to 0.4% at 0.4 min, and from
  18.2% to 5.0% and 11.5% to 0.4% at 0.2 min; lines recovered whole rose from
  48% to 59% and from 20% to 54%. A copy moves exactly as its original, which
  is what the rule uses. Through the whole grouping, without withholding, a
  copy at 0.4 min with 2 s of independent noise that drifts 30% less or more
  than its original still went from 10.3% missed and 3.6% wrong to 5.7% and
  1.6%, and from 13.2% and 3.3% to 6.3% and 1.3%; at 0.2 min from 18.9% and
  5.3% to 7.7% and 2.6%, and from 27.6% and 9.4% to 11.6% and 4.6%. Real
  peaks show no gain: with the rule off and on in the same code, the
  injections where two same-mass rows swap elution order are 20 and 17 of
  about 25,700 on 85RAW and 7 and 8 on oil, the members more than 6 s off
  their row's own order trend are 11.1% and 11.4% on 85RAW (35.8% and 37.7%
  in the rows that differ) and 9.0% and 9.0% on oil, and Matrix size and
  pooled-QC area CV are unchanged, although 10.2% of 85RAW's peaks and 0.6%
  of oil's changed group. Mass-unique compounds have no same-mass neighbour,
  so the truth set cannot see the rule on real peaks. Both bounds were chosen
  on this batch: 0.08 min on the simulated isomers, and 0.8 min because a
  1.5 min window let evenly spaced same-mass lines support a shift by one
  line (order swaps 51 on 85RAW and 19 on oil).
- **Drift seeds merge first** when one joint fit explains them; relinking
  uses the seed's frozen drift, never a fit refitted to the peaks it would
  add.
- **A flattened band is one level across the batch.** Links reach eight
  injections because a coordinate that still drifts is comparable only
  between neighbours. With a seed's drift removed that reason is gone: the
  batch state and sample shift are measured in every injection, so the fit is
  applied across a gap, not extrapolated. Flattened relinks therefore also
  join peaks any number of injections apart that agree within 0.1 min, the
  bound segments already join by. On 85RAW's simulated isomers 0.4 min apart
  this moved missed members from 13.1% to 11.9% and lines recovered whole from
  36% to 47%, with wrong members 2.2% to 2.5%. Bands that never reached six
  members have no fit and still chain only between neighbours.
- **The linking coordinate continues past an injection's map.** A map spans
  only the RT where the injection has anchors (to about 44 min of 60 on
  85RAW, where 16% of weaker peaks and 10% of measured peaks lay outside it).
  Beyond it the coordinate keeps the nearest end's offset, as Backfill does,
  instead of stepping back to the measured RT at the edge.
- **Injection adjacency only chains; identity across gaps is the level.**
  Linking neighbours within a few injections builds segments, but a compound
  need not appear in every injection: samples are often injected in tissue
  blocks and an adduct can be confined to some tissues. Two directly supported
  segments with no common injection join, however far apart they were
  injected, when their median calibrated RT agree within 0.1 min and the
  whole row keeps its precursor mass span and its level range within the same
  bounds. The batch calibration is the shared model across a gap; a feature's
  own drift fit is evidence only where its own peaks are, and extrapolating it
  over a gap made distinct compounds coincide on 85RAW. A segment whose level
  also matches a segment it shares an injection with, or two segments that
  share one, matches two compounds and joins nothing. The 0.1 min is about
  twice the batch's typical within-band scatter (robust SD 0.05 min) and is an
  operational bound chosen on one 85-injection batch, not a calibrated error
  rate; isomers seen together only by Backfill remain invisible to it.
- **A third band can connect segments that do not share a level.** Where
  the calibration leaves a line drifting, its segments do not share a level.
  A difference inside one injection does not move with that injection's shift:
  two supported segments with no common injection join when each keeps a
  steady distance (robust SD at most 0.1 min over at least two shared
  injections) to one supported band and the two distances agree within
  0.1 min. On 85RAW the two segments of the 375.20 left line are 1.97 min
  apart in calibrated RT and 1.09 and 1.04 min before the main line. A band
  that drifts on its own gives an unsteady distance and is no reference.
- **Weaker peaks show which bands are one line.** The first read of a region
  cuts every peak of each ion in every injection, and grouping links only the
  ones the Discovery standard accepts: on 85RAW 15 of the 77 injections that
  hold the 271.14 peak. The peaks only the Backfill standard accepts, near a
  CID-NL event, reach final grouping as (sample, m/z, apex RT) and nothing
  else. Linked together with the measured peaks, they join two established
  bands whose members mostly lie on one line and never share an injection.
  They never become members, split a band, count as support or hold an area,
  and a band with a single direct detection is left to Backfill as before:
  one peak follows whichever line passes nearest.
  Linking follows the nearest peak, so it can step onto the neighbouring line
  where every line of an injection jumps together. The spacing inside one
  injection survives such a jump: two bands whose members mostly sit on
  opposite sides of one pair of peaks do not join on the strength of a weak
  line or a shared distance to a third band. The direct level match above
  keeps its own co-occurrence and whole-row checks.
- **A join that fails the row checks is undone, not discarded.** Joined bands
  are checked for shape and contrast as one row. When the joined row fails and
  a band inside it passes on its own, every row that stands without the join
  is given back as it stood and only the remainder stays rejected. On 85RAW a
  band with shape consistency 0.66 joined to one with 0.53 scored 0.58 and
  took a row of 17 direct detections with it.

### Join groups and consolidate split bands

A separable valley can cut one band into two segments in some injections only,
so one compound becomes two rows; two co-eluting compounds give the same
single-injection shape, and only cross-injection behaviour separates them.
Consolidation therefore merges same-m/z groups only when their members share
one [envelope](signal-processing.md#separable-valleys) in every common sample
and the halves keep a bounded area ratio. Only adjacent lobes actually joined
in that injection contribute to the cell's integral. A lone member or Backfill
retains its measured segment. The factor of two is product policy chosen on the
8RAW split bands and true pairs of #1283: splits cut in up to seven of eight injections
had ratio ranges of at most 1.9-fold, and every true pair was resolved in some
injection. A pair resolved only by zero-scan dropouts in a weak channel stays
separate, the conservative direction.

Two established rows in a CID-NL workset can see the same ion through overlapping extraction
windows. If all positive scan intensities of one integral, on both sides of
its apex, are present unchanged in one measured lobe of the other integral,
they cannot both quantify that signal in the same injection. Equal apices,
overlapping tails or shared zero scans alone do not establish this. For alternate
views of one lobe, a direct measurement takes precedence over MS1-only Backfill;
for equally supported views, the more complete scan record takes precedence.
This selects a quantity, not a chemical identity or a different row membership.

### Reject rows without one elution shape

A compound elutes with the same shape in every injection, give or take
intensity; background plateaus, noise texture and tail extensions show a
different slice of signal in each, with signal-to-noise that can equal a true
peak's, so no single-peak measure separates them. Comparing members' scaled
shapes rejects such rows, and also rows whose members are different peaks in
different injections; regrouping them is a separate problem. On the 8RAW
review of #1283 the rule removed 7 of 16 reviewed background rows and 14 other
rows, mostly rows mixing different peaks; background rows whose slices happen
to share one shape stay. The window and floor are product policy, not a
calibrated error rate.

## Evidence

This page describes the source, which is not scientific validation; local
diagnostics support only the data they compared, and tests confirm declared
behavior. Retained fixtures and their interpretation are owned by the
[Diagnostic Ledger](../agent/diagnostic-ledger.md); evidence labels follow the
[Product Validation Contract](../agent/product-validation-contract.md).
