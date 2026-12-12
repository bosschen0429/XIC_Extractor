---
status: accepted
---

# Keep cross-sample membership fixed during Backfill

Cross-sample grouping decides which observations belong together. Backfill
can recover evidence for a missing cell once grouping is fixed. It cannot
reopen membership or create a new row.

The proposed ModeTrack refinement was retired in #601. The current grouping
and Backfill rules live in [Alignment](../product/alignment.md).
