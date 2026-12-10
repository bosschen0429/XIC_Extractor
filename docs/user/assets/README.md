# Guide Assets

Files used by the [user guides](../README.md) and the developer maps.

- `guide.css` styles every published user page; the page template is in
  `xic_workbench/user_guide.py`.
- `targeted-workspace.png` and `untargeted-workspace.png` are Workbench
  screenshots embedded in the Targeted and Untargeted pages. Retake them when
  the setup pages change, with local paths replaced by neutral example paths.
- `untargeted-statistics.png` is the statistics card of one 85-RAW tissue
  curation (groups Tumor, Normal and Benign fat), captured at 1080 px wide and
  2x scale with the output path replaced by a neutral one. Retake it when the
  statistics card changes.
- `labels/<slug>.svg` are the synthetic figures beside each result label in the
  Targeted page. Each is a short hand-edited SVG with its own light background,
  so it reads in either guide theme; it carries no text, because the guide
  names the label and the legend. A label added to
  `xic_extractor/output/result_labels.py` needs a row and a figure there
  (`tests/test_result_labels.py`).
- `rt-drift/` holds the figures of the [RT 漂移模型](../rt-drift.md) page.
  `anchor-selection.svg` and `shape-borrowing.svg` are hand-edited schematics.
  The other four are drawn from one Alignment run's grouping snapshot (an
  Alignment run with `--save-grouping-inputs`) by
  `tools/rt_drift_guide_figures.py`; the page names that run's injection
  count. Redraw them when the RT drift model changes (`alignment.rt_drift`), then
  update the numbers the page quotes from them:

  ```powershell
  .venv\Scripts\python.exe -m tools.rt_drift_guide_figures output/<run>/grouping-inputs.pickle.gz --mz 348.21
  ```

  To show the same figures for another single-batch run, pass its snapshot
  and `--output-dir`; `--mz` picks the drift anchor to decompose (only drift
  anchors can be decomposed), and the page's example is m/z 348.21.

The SVG maps below are implementation responsibility maps linked from the
[developer reading path](../../development/README.md). They are not embedded
in the user guides and are not published in the application ZIP.

| Diagram asset stem | Question |
| --- | --- |
| `core-processing-map` | What processing and decisions are shared? |
| `targeted-workflow` | How do I prepare, run, and review a batch? |
| `untargeted-modes` | Where does each run mode start and stop? |
| `evidence-decisions` | How do peak evidence, membership, and numeric answers differ? |
| `execution-boundaries` | Who coordinates, decides, publishes, and reads? |
| `raw-matrix-journey` | How does evidence reach Matrix, and where does a diagnostic branch stop? |

Each `<stem>.svg` is a static, light-theme diagram derived from
[Archify 3.1.0](https://github.com/tt-a1i/archify) and the adjacent
`<stem>.architecture.json`. Only the JSON, lightweight SVG, and guide styles
are tracked; complete interactive HTML, receipts, and screenshots stay under
ignored `output/`. Reading the guides requires no JavaScript, Node.js, server,
or remote assets. SVGs use system fonts rather than embedded font bundles;
font appearance can vary across computers. Archify-derived paint and geometry
are covered by [`archify-LICENSE.txt`](archify-LICENSE.txt).
[`guide-maps.css`](guide-maps.css) styles the additional embeds.

Edit the JSON, not the generated SVG. When a represented responsibility
changes, recheck its source ranges and set `meta.repository.revision` to the
committed source revision being described. For web source links, use a
revision already published to the remote; otherwise
select `link_mode: "local-only"`. From the repository root, with
`ARCHIFY_ROOT` pointing to an installed Archify 3.1.0 skill package, generate
and verify in ignored storage, then export the SVG:

```powershell
$map = 'core-processing-map' # Choose a stem from the table above.
node "$env:ARCHIFY_ROOT/bin/archify.mjs" finalize architecture `
  "docs/user/assets/$map.architecture.json" `
  "output/core-map-review/$map.html" `
  --repo-root . --quality showcase --out-dir output/core-map-review --json
if ($LASTEXITCODE -ne 0) { throw 'Archify verification failed' }
.venv\Scripts\python.exe tools/export_guide_svg.py `
  "output/core-map-review/$map.html" "docs/user/assets/$map.svg"
if ($LASTEXITCODE -ne 0) { throw 'SVG export failed' }
```

The documentation-only exporter supports the classic Architecture preset in
Archify 3.1.0 for the current node-and-edge maps. It retains authored geometry,
colors, labels, tooltips and static paint, but removes viewer metadata,
animation steps, unused styles/variables/definitions and embedded fonts. Node
outlines and edge-label masks keep their static paint without viewer selectors.
Structural-frame layouts require an exporter update and are rejected rather
than silently losing their context-sensitive paint.
The SVG is not an interactive source inspector; source references remain in
the JSON and local full HTML. Check the tool's format assumptions before
upgrading Archify.

Commit the JSON and generated SVG together. Use a fresh `--out-dir` for a
later candidate. Inspect the embedded and standalone SVG in a browser for
colors, labels, arrows, and narrow-screen containment. Archify's HTML checks
do not validate the exported SVG. The guide text remains the detailed,
accessible explanation, and the standalone SVG link allows browser zoom.
