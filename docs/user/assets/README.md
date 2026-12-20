# Guide Assets

Files used by the [user guides](../README.md) and the developer maps.

- `guide.css` styles every published user page; the page template is in
  `xic_workbench/user_guide.py`.
- `targeted-workspace.png` and `untargeted-workspace.png` are Workbench
  screenshots embedded in the Targeted and Untargeted pages. Retake them when
  the setup pages change, with local paths replaced by neutral example paths.
- `targeted-overview.png`, `targeted-samples.png` and `targeted-review.png`
  follow one synthetic 8-injection example from the overview to `Sample_03`'s
  XIC, captured from a 1440 px wide window at 1.5x scale. Retake all three
  together when any of those views changes, and check the values quoted in the
  Targeted and interpretation pages.
- `untargeted-statistics.png` is the statistics card of one 85-RAW tissue
  curation (groups Tumor, Normal and Benign fat), captured at 1080 px wide and
  2x scale with the output path replaced by a neutral one. Retake it when the
  statistics card changes.
- `instrument-check.png` is the instrument check card of one real 93-injection
  batch, captured at 1080 px wide and 2x scale with the folder and sample name
  replaced by neutral ones. Retake it when that card changes.
- `labels/<slug>.svg` are the synthetic figures beside each result label in the
  Targeted page. Each is a short hand-edited SVG with its own light background,
  so it reads in either guide theme; it carries no text, because the guide
  names the label and the legend. A label added to
  `xic_extractor/output/result_labels.py` needs a row and a figure there
  (`tests/test_result_labels.py`).
