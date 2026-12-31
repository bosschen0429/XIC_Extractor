# Guide Assets

Files used by the [user guides](../README.md) and the developer maps.

- `guide.css` styles every published user page; the page template is in
  `xic_workbench/user_guide.py`.
- `targeted-workspace.png` and `untargeted-workspace.png` are Workbench
  screenshots embedded in the Targeted and Untargeted pages. Retake them when
  the setup pages change, with local paths replaced by neutral example paths.
  Both are 1280×800 at 1.5x scale, the size at which each page fits one screen.
- `targeted-review.png` is the review of the synthetic result in
  `tests/targeted_review_fixtures.py`, captured at 1080 px wide and 2x scale.
  Retake it when that review changes.
- `untargeted-method.png` is the method dialog of the built-in dR method with PI
  switched on, captured from a 1280×800 page at 1.5x scale. Retake it when that
  dialog changes.
- `untargeted-review.png` and `untargeted-curation.png` are the review and the
  curation page of one synthetic 8-sample result, captured at 1.5x scale from
  1440×980 and 1440×1075 pages. Retake them when those pages change.
- `untargeted-statistics.png` is the statistics result of one 36-RAW tissue
  curation (groups Tumor, Normal and Benign fat), captured at 1080 px wide and
  2x scale with the output path hidden. Retake it when the
  charts change.
- `dda-exclusion.png` and `dda-review.png` show one solvent blank with a
  test target overlapping one of two named exclusions. Capture both at
  1280×800 with a neutral RAW path and the local output path hidden.
- `instrument-check.png` is the instrument check card of one real 93-injection
  batch, captured at 1080 px wide and 2x scale with the folder and sample name
  replaced by neutral ones. Retake it when that card changes.
- `labels/<slug>.svg` are the synthetic figures beside each result label in the
  Targeted page. Each is a short hand-edited SVG with its own light background,
  so it reads in either guide theme; it carries no text, because the guide
  names the label and the legend. A label added to
  `xic_extractor/output/result_labels.py` needs a row and a figure there
  (`tests/test_result_labels.py`).
