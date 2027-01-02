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
- **Shared controls and drafts.** Keep label width stable on selection; CSS owns
  visual states and spacing while JavaScript sets semantic state and computes
  data-dependent geometry. Route modal Cancel, Escape and backdrop clicks
  through `requestClose()`, bind multi-field editors (sample, target, method)
  with `bindDraft` to confirm discarding changes, and keep immediate edits
  (including DDA exclusion settings) out of the draft flow. `Ctrl+Enter` submits
  the innermost editor.
- **Detail on focus, comparison intact.** Show the answer at rest, including any
  fact that changes what will run or how a result reads (e.g. excluded sample
  names), and reveal secondary values beside the focused item on pointer or
  keyboard focus, snapped to real acquired points, clear of the compared marks,
  and dismissed on leave or blur. When comparing series or marks, dim unfocused
  peers only enough to establish focus while keeping their shape legible.
- **Honest provenance and clear signifiers.** Distinguish measured values from
  configured, fallback or missing data, and distinguish no-match evidence from
  absent acquired data. Keep routine states quiet and surface limitations that
  affect interpretation. Make interactive controls visibly distinct from static
  labels with matching keyboard focus, activation and `Esc` reversal, returning
  focus to the trigger on close.
- **The software catches up, the user decides.** Keep what is on screen equal to
  what the next action will use: refresh stale state yourself and name what
  changed. Absorb cost-free single-answer steps; leave slow or ambiguous steps
  to the user. Block an action only when it cannot succeed, and take the user to
  the field to fix.

## Styling, Themes & Measurement Formatting

- **Single token source**: Workbench and Inspector share
  [`tokens.css`](../xic_workbench/assets/tokens.css) (review layout in
  [`inspector.css`](../xic_inspector/rendering/assets/inspector.css), shared
  labels/tooltips in `shared_ui.js`). Choose tokens by semantic role rather than
  current colour; `scripts/check_frontend_assets.py` enforces allowed tokens,
  radii, sizes and widths. Keep font sizes in `rem` so user text scale applies
  everywhere.
- **Hierarchy & contrast**: Build hierarchy by stepping surface lightness and
  dimming secondary text before adding borders, size or weight. Split accent and
  status roles into stroke/mark tokens versus text-bearing fill tokens so vivid
  line colours are not reused directly behind small text. Verify every supported
  theme and fallback against the actual surface directly behind the text.
- **Typography & numbers**: Keep Chinese headings at natural tracking and let
  mixed-script prose wrap around short measurements (`20 ppm`) as a unit. Use
  tabular digits, right-align measurement columns with headers, and format all
  displayed m/z, RT, area/intensity, ppm, percentage, mDa and Da values through
  `number_format.js` so every page agrees. Write a negative sign as `−` and
  leave zero unsigned; a value short of the limit it is judged against never
  rounds onto it (it gains digits until it reads apart, e.g. `−9.999` beside a
  10 ppm limit). PCA explained variance keeps one decimal, user-entered values
  stay as entered, and saved ion labels (such as `-2.0157`) and the inputs that
  read them back keep the ASCII hyphen. Preserve full source precision only when
  values leave for an instrument (DDA exclusion lists) or serve as a calibration
  reference (lock masses).
