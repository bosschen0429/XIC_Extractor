# Backfill

Backfill（回填）revisits a missing cell after Discovery and Alignment have
established an owner-backed Target or cross-sample group. A revisit can produce
a local observation; it does not create a group, decide membership, count a
detection or grant [writer authority](decision-policy.md#writer-authority).
The code and its tests own how each step works; this page keeps what no single
module states: the boundaries across modules, the reasons behind them, and
their limits.

## Boundaries Across Modules

- **Which cells.** Backfill searches every empty cell of an established
  group: the rows the Matrix publishes are the rows it completes.
- **No new evidence.** A Backfill candidate never adds a direct SUPPORT vote,
  trains RT anchors or establishes a row.
- **No moved members.** Initial members stay in their groups; Backfill refits
  no band, moves no member and creates no group. Only CrossSample can admit a
  missing-sample member, and only with unique SUPPORT.
- **No wider search.** Backfill evaluates what was acquired within the bounded
  query; it never widens the acquired window or reopens RAW to search
  elsewhere, and a wider signal context for integration admits no candidate
  outside the query.
- **A value is not membership.** A `backfilled` cell can hold a value without
  its sample becoming a detected member.
- **Targeted.** Backfill acceptance alone never counts an analyte; an accepted ISTD
  receipt is identity confirmation. Recovery uses only evidence the run
  already acquired, and ISTDs and recovered samples never become analyte
  SUPPORT votes.
- **Switched off** means not searched: no completed-empty receipt, zero or
  SUPPORT is minted.

## Why It Works This Way

- **Query RT, not group RT.** Each sample is searched at an RT forecast from
  its same-cohort neighbors in injection order, so steep drift is followed
  rather than lagged. In Untargeted CID-NL, each band is forecast in the coordinate that predicts
  its own held-out peaks better: calibrated RT with its drift fit, or raw RT
  when the band does not move with the batch's anchors. In a tie, the coordinate
  that established the band's membership is retained. Backfill fits its local
  forecast to accepted observations, never to newly filled cells. The apex tolerance is
  based on those held-out residuals, with a floor of 12 seconds or the band's
  median peak half-width, whichever is larger, capped by the acquisition window.
  A narrow peak alone does not establish a more accurate cross-sample location.
  In Untargeted, the distance beyond those neighbors does not by itself
  invalidate the fitted location. A group-center fallback is not a fitted
  location. The center stays a reference and display coordinate, not an identity key.
- **A row's place picks between same-mass peaks.** A forecast names an RT,
  and the peak found there may be the other one of a row's two
  [same-mass peaks](alignment.md#why-it-works-this-way). Where the row's place
  is known and the found peak stands where the companion stands, Backfill
  measures the segment on the row's side of the same XIC instead, provided
  that segment has the row's empty side empty itself. Admission refuses a
  found peak that is still the companion's (`claimed_elsewhere`).
- **Unreliable localization does not block.** When held-out residuals are too
  large, Backfill still evaluates qualified candidates inside the acquired
  window, flagged as low confidence, rather than guessing a peak or widening
  the search; a reliably localized claim wins over an unlocated rival.
- **Missing Discovery events prove nothing.** The Discovery scan range can be
  narrower than a peak, so the absence of a Discovery event is not proof of
  missing local CID-NL.
- **One claim per peak.** When two reliably located Untargeted rows claim
  the same physical peak, a forecast bracketed by its fitted neighbors in
  injection order takes precedence over a one-sided extrapolation. With equal
  support, the smaller apex-to-query RT difference wins, with ties settled
  by measured peak facts. A forecast cannot displace an existing owner.
  Same apex plus overlapping windows is not enough to block a recovery,
  because same-apex windows can hold different ions.
- **One search, whatever the initial answer.** HOLD, REJECT and a sample
  without NL are revisited the same way; the initial capture's candidate
  peaks never fill a cell. The sample's own NL scans inside the query can
  make the peak found there SUPPORT (`detected`); a peak they relate to only
  partially or ambiguously stays MS1-only. A completed search that finds no
  peak is `searched_no_observation`.

## Limits

- The safeguard against extrapolating an unstable slope and the apex tolerance
  are operational bounds, not calibrated confidence intervals or identity decisions.
- The background screen (local prominence above three robust noise SDs) is
  conservative, not a measured blank false-positive rate or an absence claim.
  A reliably located revisit also accepts instrument-reported scans that
  stand alone between unreported ones, however few: they have too few points
  for a top, continuity or contrast of their own. This is product policy
  chosen on one 85-injection batch; its false-positive rate is not measured.
- The physical-view tolerance is a comparison tolerance, not an error
  estimate; nearby RT, overlapping bounds, similar area or high correlation
  prove neither identity nor separation.
- No search-coordinate basis establishes zero perturbation or permission to
  write a value.
- `alignment_backfill_cell_evidence.tsv` can be empty when no eligible cell was
  accepted; a population check needs a fixture known to exercise this path.
