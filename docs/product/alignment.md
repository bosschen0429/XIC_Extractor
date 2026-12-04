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
- Disposition decides output inclusion: only an `established` group becomes a
  Matrix row; every other disposition is archived. Observation-only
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
- **Same-mass neighbours come from the peak's own XIC.** Every measured peak
  carries the other segments of the XIC it was measured in that lie 0.1 to
  1.5 min from its apex and are at least 5% of its height: the other peaks of
  its mass in its own injection. They are read once, when the peak is
  measured, kept with the peak and in the grouping snapshot, and are the only
  answer linking, joining, a row's place and Backfill use. A neighbour at
  least 20% as tall is comparable: another compound's peak, not a shoulder.
  The XIC holds 94% of the same-mass peaks Discovery accepted in the same
  injection, 60% of the weaker peaks final grouping reads, and peaks no
  CID-NL event marked.
- **A shift two same-mass pairs share is linked first.** Peaks of one mass
  around one RT keep their elution order and spacing between injections,
  whatever moves them. Nearest-first alone loses that: when a compound steps
  by about half the distance to a same-mass neighbour, or drifts that distance
  within the eight injections a link may span, its peak is as near to the
  neighbour's earlier peak as to its own. A link implies a shift between its
  two injections; when both peaks have a comparable neighbour within 0.8 min
  at offsets agreeing within 0.08 min, the shift also joins that pair, and
  the link is made before every link without such a pair. A mass with one
  peak in every injection links as before. The evidence is simulated isomers
  on 85RAW: every mass-unique compound copied 0.2 or 0.4 min later, copy and
  original seeing each other in their XIC, the scored compound's elution
  family withheld from every model. At 0.4 min missed members fell from 9.3%
  to 2.0%, wrong members from 1.7% to 0.3% and lines recovered whole rose from
  62% to 81%; at 0.2 min from 14.9% to 2.5%, 8.3% to 0.4% and 23% to 75%.
  Mass-unique compounds have no same-mass neighbour, so the truth set cannot
  see the rule on real peaks. The bounds were chosen on this batch: 0.08 min
  on the simulated isomers; 0.8 min because a 1.5 min window let evenly
  spaced same-mass lines support a shift by one line (order swaps 51 on 85RAW
  and 19 on oil); and 20% because shorter segments paired shifts by chance:
  replaying 85RAW's final grouping, the injections where two same-mass rows
  swap elution order were 44 with every neighbour counted and 24 with
  comparable ones only.
- **A row keeps its place between two same-mass peaks.** Two compounds of
  one mass keep their elution order in every injection, but where a
  coordinate is off by about their distance the wrong one is the nearer. A
  row is the earlier of two when nine in ten of its direct peaks have no
  neighbour before them and at least three have a comparable one after them,
  and the later of two the other way round. Final grouping releases a member
  that stands where the companion stands, with a neighbour at least half its
  height on the row's empty side and no comparable one on the other, and gives
  the row that injection's peak in the row's place where a smaller band holds
  it. [Backfill](backfill.md) reads the same place. A member with comparable
  neighbours on both sides is one of three and is not judged; only a side
  that is always empty places a row, because which other compounds of the
  mass a sample holds varies with the tissue. On 85RAW the m/z 348.212 row
  took the 12.29 min peak in five injections, each with a peak 0.7 to 1.2 min
  before it left in a rejected five-member band; it now holds the earlier
  one, as `BenignfatBC1067_DNA` at 11.50 min. The bounds come from three rows
  of this batch. A released cell with no peak in the row's place stays empty:
  a removed wrong value is not replaced by a guess.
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
  opposite sides of one pair of peaks, as their own XICs show, do not join on
  the strength of a weak line or a shared distance to a third band. The direct level match above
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
