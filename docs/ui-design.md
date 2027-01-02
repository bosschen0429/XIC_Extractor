# UI Design Principles

UI serves UX. Scientific analysis carries heavy intrinsic cognitive load; every
element on screen earns its place by reducing extraneous load and friction.

## Workflow

Follow these three gates in order before merging any UI change:

1. **Start at the screen's decisions.** Each screen's guide lists the 2–4
   ordered judgements its user makes, each with one primary visual home in
   reading order, ending at the screen's one primary action
   ([Targeted review](user/targeted.md#看結果),
   [Untargeted review](user/untargeted.md#看結果),
   [instrument check](user/README.md#儀器檢查)). Before the first edit, open
   the current screen on real data, capture it, and count the clicks, hovers
   and scrolls each common task takes; that capture and count are the baseline
   for gate 3. A change to a judgement, its order or its steps edits the guide
   first, and a screen without a list gets one. When the layout is open, confirm
   the direction with one sketch or screenshot on real data before building.
2. **Audit single ownership before coding.** Every fact, judgement and
   interaction has one owner—visually and in code. Test every remaining element
   against the decision list: delete anything that changes no decision instead
   of moving it into a sidebar, collapsed drawer or second table. Remove a
   static view or control once another path truly delivers the same result with
   no more effort (keep a sole capability entry when no equivalent path exists).
3. **Verify in the real host and messy data.** Recount each common task: a
   change that raises its clicks, hovers or scrolls is a regression to redesign,
   unless the extra step prevents a loss that Stop or undo cannot recover. Run
   inside the actual host container, mount mode and theme shell—never rely on an
   isolated harness in a different mode or clean synthetic fixtures alone. Test
   messy real cases (dominant off-target peaks, missing measurements, worst
   mismatches) and each loading, empty and failed state. Look at screenshots at
   supported desktop widths first (phones are not a target), then operate every
   state transition (hover, selection or pin, toggles, keyboard focus and blur,
   narrow windows), confirming zero layout shift, clean overlay dismissal,
   non-occluding tooltips, zero console errors and readable contrast against the
   actual surface directly behind each text element.

A comment on one element is evidence of a principle: name the principle, fix
the same problem across the rest of the view, and leave unrelated layout alone.

## Design Invariants

- **Charts lead; frame the subject.** Give the primary plot room to carry the
  answer and frame its default view around the subject of judgement, with a
  toggle for wider context where the subject stays marked. Admit text only
  where position, shape or colour cannot carry the meaning (answer, scale,
  unplottable state, action); redraw any mark that needs a sentence to read.
- **One concept, one owner.** State each fact once, give each action one entry
  placed beside what it acts on, and assign one event/state owner per chart or
  control so host and child views never compete. Keep batch-invariant settings
  off per-item views.
- **One reading flow, still under interaction.** Keep one dominant reading
  direction per view; separate any directional turn or side-by-side group with
  clear whitespace or a divider. Align paired chart axes and keep uniform table
  row height. Update values in place across hover, selection, pin and toggle so
  rows, columns and plots hold still. Align controls to the content column they
  act on, space sibling sections evenly, and fit the judgement and its primary
  action in the first 1280×800 screen; reclaim empty rows before hiding content.
- **One axis, one primary action.** Setup, curation and tool pages share one
  centred column (`--column`). Place the action beside a single input or below
  the last group of inputs in a longer form. Show results below the action.
  A wider chart stays centred on the column. Keep later steps visible but
  inactive until their inputs are ready. Invalidate them when those inputs change.
- **Shared controls.** Use `.secondary-tabs` for secondary navigation. Keep the
  label width stable on selection. Use `--data-row` for dense comparisons,
  `--list-row` for selectable lists and `--editor-row` for rows with inputs.
  CSS owns visual states and spacing. JavaScript sets semantic state and
  computes data-dependent chart geometry and pointer positions.
- **Drafts.** Route Cancel, Escape and backdrop clicks through `requestClose()`.
  Sample, target and method editors use `bindDraft` to confirm discarding changes.
  Ctrl+Enter submits the innermost editor. Keep immediate edits, including DDA
  exclusion settings, out of the draft flow.
- **Detail on focus, comparison intact.** Show the answer at rest, including any
  fact that changes what will run or how a result reads (e.g. the names of
  excluded samples), and reveal secondary values beside the focused item on
  pointer or keyboard focus, snapped to real acquired points, clear of the
  compared marks, and dismissed on leave or blur. When comparing series or
  marks, dim unfocused peers only enough to establish focus while keeping their
  shape legible.
- **Honest provenance and clear signifiers.** Distinguish measured values from
  configured, fallback or missing data, and distinguish no-match evidence from
  absent acquired data. Keep routine states quiet and surface limitations that
  affect interpretation. Make interactive controls visibly distinct from static
  labels with matching keyboard focus, activation and `Esc` reversal, returning
  focus to the trigger on close.
- **The software catches up, the user decides.** Keep what is on screen equal to
  what the next action will use: refresh stale state yourself and name what
  changed, as when the sample list updates on returning to the window. Absorb
  cost-free single-answer steps; leave slow or ambiguous steps to the user. Block
  an action only when it cannot succeed, and take the user to the field to fix.
- **One style per role.** Reuse semantic tokens, type sizes, control heights
  and tooltip styles across a view and across Workbench/Inspector
  (`xic_inspector/rendering/assets/inspector.css`, e.g.
  [Targeted review](user/targeted.md#看結果)) without forcing a table or layout
  form where a direct graphic answers better.

## Styling And Themes

Choose style tokens by semantic role rather than current colour
(`scripts/check_frontend_assets.py` rejects undefined tokens, raw colours, type
sizes and radii, and layout widths outside its list); extend owning
definitions and fallbacks instead of borrowing unrelated tokens. Build
hierarchy by stepping surface lightness and dimming secondary text before
adding borders, size or weight, keeping secondary values readable for repeat
lookup. Split accent and status roles into stroke/mark tokens versus
text-bearing fill tokens so vivid line colours are not reused directly behind
small text. Verify every supported theme and fallback, measuring computed
contrast against the actual surface directly behind the text while holding
copy, layout and weight fixed for before/after checks.

Use `--radius-sm` for controls, tables and tooltips, `--radius` for panels,
menus and dialogs, and `--radius-mark` for small marks inside a plot or legend.

## Typography

Workbench and its read-only Inspector views share
[`tokens.css`](../xic_workbench/assets/tokens.css). Keep sizes in
`rem` so the user's text scale applies to controls, tables and chart labels.
Keep review layout with the component in `inspector.css`. The workspace
positions the review region. Shared label and tooltip helpers live in
`shared_ui.js`, independent of the curve renderer.

| Size token | Default | Content |
| --- | ---: | --- |
| `--title-size` | 20px | Page title, selected target and sample, primary result |
| `--section-size` | 16px | Section and dialog headings, secondary totals |
| `--body-size` | 14px | Body text, inputs and item names |
| `--label-size` | 13px | Controls, table values and method details |
| `--caption-size` | 12px | Axis labels, badges, column headings and hints |

Use unitless `--leading-*` ratios for symbols, controls, titles, compact rows
and prose. Choose `--weight-*` by emphasis within a size. Keep secondary text
legible with the theme's `--muted` and `--subtle` colours. Use `--opacity-*`
for interaction states, leaving data marks and animation independent.

Keep Chinese headings at natural tracking and balance their lines. Let
mixed-script prose wrap around short measurements such as `20 ppm` as a unit.
Use tabular digits and right-align each measurement column with its header.
Format measurements with `number_format.js` so a value reads the same on every
page:

| Measurement | Format | Used for |
| --- | --- | --- |
| m/z | `258.1085` | Lists, titles and details |
| RT | `9.05` | Lists, titles and tables |
| RT of one scan or boundary | `9.046` | Plot readings and peak details |
| Area and intensity | `3.12E+04` | Values; one decimal on axes and colour scales |
| Mass deviation in ppm | `+2.3`, `−12.4` | Readings, tables and notes; whole numbers on plot labels |
| m/z distance in ppm | `4.2`, `1,250` | Distance to the searched m/z; whole numbers from 100 |
| Percentage | `39%`, `8.3%` | Ratios; one decimal below 10 |
| Mass error in mDa | `+0.8`, `−1.2` | Observed minus expected m/z |
| Mass difference in Da | `+1.0034`, `−18.0106` | Spacing between ions |

Write a negative sign as `−` and leave zero unsigned. A value short of
the limit it is judged against never rounds onto it: it gains digits until it
reads apart, so `−9.999` beside a 10 ppm limit stays `−9.999`. PCA explained variance keeps one
decimal (`45.6%`). Show a value the user entered as entered. Saved ion labels
such as `-2.0157` and the inputs that read them back keep the ASCII hyphen.

Keep the source precision where the value leaves for an instrument (DDA
exclusion lists) or serves as a calibration reference (lock masses).

In review details, place a heading 0.25rem from its values and leave 1.5rem
between stacked groups. A rule under the table header anchors the columns.
