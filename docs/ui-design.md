# UI Design Principles

Workbench and Inspector organize the interface around the user's question and
next decision, rather than the controls or internal data available to display.
The direction is less to guess, remember and find, and no unnecessary
decisions, with every useful capability kept: remove what repeats, let position
do the explaining, and let the interface take the steps that need no judgement.
Implementation and review use these principles:

- **Answer → evidence → details.** Define the minimum workflow by the answer
  the user can obtain. Reuse the domain owner's search and evaluation before
  presenting results; the renderer exposes those results and links directly to
  their evidence. Manual scan browsing serves additional investigation, not
  work the existing method can already do.
- **Remove before hiding.** Delete redundant labels, counts and explanations
  before moving useful secondary information into details. State a fact once
  and give an action one entry. Collapsing clutter alone does not simplify the
  workflow. Keep what the user would otherwise have to remember or guess:
  field names, units, the current filter and selection scope, and settings
  that affect the result.
- **Place it where it is used.** Put a control or value beside what it acts on
  or describes, so position replaces explanation: a sample's curve is requested
  from that sample's row, not from a separate panel that lists the samples
  again and needs a sentence pointing to it.
- **Absorb what has one answer.** When a step has one sensible outcome and no
  cost, the interface takes it: it resumes the request that was waiting for a
  missing folder, and lists plotted samples before the rest. A step that takes
  noticeable time or has more than one reasonable answer stays the user's to
  start. What the interface did on the user's behalf stays visible in the
  result, such as a row that was read and had no usable signal.
- **Concise, not ambiguous.** Omit relationships obvious from context, but keep
  the quantities and relationships needed for interpretation. A two-position
  comparison can say `Δm/z` without repeating both position names; a support
  label must still identify what evidence supports what result.
- **Terse copy everywhere.** Every hint, status, note and error uses the
  shortest wording that still says what to fill or what happened, in the same
  register across the interface: no rationale, no restating nearby labels, one
  example at most. Mixed lengths and tones read as clutter.
- **Quiet routine results, visible limitations.** An overview need not repeat
  the same no-finding message for every item. Keep distinctions such as no
  matching evidence versus no acquired data available, and surface failures or
  uncertainty when they affect the user's interpretation or next action.
- **Keep annotations connected.** Place labels near their evidence, with space
  or leader lines where needed. Moving a label out of a plot must preserve its
  visual association with the marked feature.
- **One style per role.** Elements that do the same job look the same across a
  page: one type size for a view's body text, legend and axis ticks; one height
  and corner radius for controls in the same row or panel; one tooltip style.
  Express the same meaning the same way everywhere, such as line style for a
  sample's origin. A variant needs a reason the reader can see.
- **Balanced and symmetric.** Use the available space so the visual centre of
  a page or panel sits in the middle, not off to one side. A chart or table
  spans its container rather than stopping at an arbitrary width; a row with
  content at one end gives the empty end to related content, such as a legend
  beside the chart tools; side-by-side panels end at the same height.
  Neighbours align: paired charts share their plot baseline, tick labels and
  axis titles, and a table keeps one row height, so text that would wrap a row
  goes into its tooltip or truncates with the full text kept. Balance is not
  equal weight: the answer stays the visual focus through size, position and
  contrast, which is how the layout leads limited attention.

## Interface Verification

Verify the answer-to-evidence journey with representative data in the actual
interface. Check that the user can identify the result and reach its evidence
without searching internal records or reconstructing missing relationships;
working controls and passing tests alone do not establish this. Check style and
balance by measuring computed sizes, heights and positions on the real page at
the widths it supports, not by eye alone; a screenshot shows what to measure. When a user
requests a principle applied across a view, inspect that view for the same
problem; a local annotation alone does not authorize a wider redesign.

## Styling And Themes

Workbench and Inspector choose style tokens by semantic role, not by current
color: warnings, selection, disabled controls and actions keep their own
meanings. If a role is missing, extend the owning style definitions and their
fallbacks instead of borrowing an unrelated token. Verify the component in the
themes and fallbacks the UI actually supports.
