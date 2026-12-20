# UI Design Principles

UI serves UX. Scientific analysis carries heavy intrinsic cognitive load; every
element on screen earns its place by reducing extraneous load and friction.

## Workflow

Follow these three gates in order before merging any UI change:

1. **Name the user's decisions first.** Write the 2–4 ordered judgements the
   user makes on this screen before inspecting or rearranging existing fields.
   Assign one primary visual home per judgement in reading order. When the
   layout is open, confirm the direction with one sketch or screenshot on real
   data before building.
2. **Audit single ownership before coding.** Every fact, judgement and
   interaction has one owner—visually and in code. Test every remaining element
   against the decision list: delete anything that changes no decision instead
   of moving it into a sidebar, collapsed drawer or second table. Remove a
   static view or control once another path truly delivers the same result
   (keep a sole capability entry when no equivalent path exists).
3. **Verify in the real host and messy data.** Run inside the actual host
   container, mount mode and theme shell—never rely on an isolated harness in a
   different mode or clean synthetic fixtures alone. Test messy real cases
   (dominant off-target peaks, missing measurements, worst mismatches). Look at
   screenshots at supported widths first, then operate every state transition
   (hover, selection or pin, toggles, keyboard focus and blur, narrow widths),
   confirming zero layout shift, clean overlay dismissal, non-occluding
   tooltips, zero console errors and readable contrast against the actual
   surface directly behind each text element.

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
  rows, columns and plots hold still.
- **Detail on focus, comparison intact.** Show the answer at rest and reveal
  secondary values beside the focused item on pointer or keyboard focus,
  snapped to real acquired points, clear of the compared marks, and dismissed
  on leave or blur. When comparing series or marks, dim unfocused peers only
  enough to establish focus while keeping their shape legible.
- **Honest provenance and clear signifiers.** Distinguish measured values from
  configured, fallback or missing data, and distinguish no-match evidence from
  absent acquired data. Keep routine states quiet and surface limitations that
  affect interpretation. Make interactive controls visibly distinct from static
  labels with matching keyboard focus, activation and `Esc` reversal, returning
  focus to the trigger on close. Absorb cost-free single-answer steps; leave
  slow or ambiguous steps to the user.
- **One style per role.** Reuse semantic tokens, type sizes, control heights
  and tooltip styles across a view and across Workbench/Inspector
  (`xic_inspector/rendering/assets/inspector.css`, e.g.
  [Targeted review](user/targeted.md#看結果)) without forcing a table or layout
  form where a direct graphic answers better.

## Styling And Themes

Choose style tokens by semantic role rather than current colour
(`scripts/check_frontend_assets.py` rejects raw hex outside token definitions
and undefined `var(--...)` tokens); extend owning
definitions and fallbacks instead of borrowing unrelated tokens. Build
hierarchy by stepping surface lightness and dimming secondary text before
adding borders, size or weight, keeping secondary values readable for repeat
lookup. Split accent and status roles into stroke/mark tokens versus
text-bearing fill tokens so vivid line colours are not reused directly behind
small text. Verify every supported theme and fallback, measuring computed
contrast against the actual surface directly behind the text while holding
copy, layout and weight fixed for before/after checks.
