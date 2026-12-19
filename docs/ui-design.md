# UI Design Principles

Workbench and Inspector organize the interface around the user's question and
next decision, rather than the controls or internal data available to display.
The direction is less to guess, remember and find, and no unnecessary
decisions, with every useful capability kept: remove what repeats, let position
do the explaining, and let the interface take the steps that need no judgement.
Charts and tables carry the page; text supports them.
Implementation and review use these principles:

- **Answer → evidence → details.** Define the minimum workflow by the answer
  the user can obtain. Reuse the domain owner's search and evaluation before
  presenting results; the renderer exposes those results and links directly to
  their evidence. Manual scan browsing serves additional investigation, not
  work the existing method can already do.
- **Charts and tables lead, text supports.** Give the space to the plot or
  table that answers the question, and let position, colour and shape say what
  they can. Start a view with no text and admit a word only where the picture
  cannot carry it: the answer, a name, unit or scale a mark cannot be read
  without, a state that cannot be drawn (waiting, baseline not ready, not
  comparable), and an action. When a mark needs a sentence to be understood,
  redraw the mark.
- **Detail on focus.** At rest a view shows the answer and what is needed to
  read it. One item's name and values appear when the pointer or the selection
  is on it, beside that item, and the view returns to the selection when the
  pointer leaves. A dense chart names the focused column only, which keeps the
  name on its column.
- **Still under interaction.** Moving a cursor, slider or selection updates
  values in place. Rows, columns and heights hold: reserve room for the largest
  state so nothing shifts or redraws while the user is reading.
- **Remove before hiding.** Delete redundant labels, counts and explanations
  before moving useful secondary information into details. Information that
  changes no decision is deleted, not collapsed. State a fact once
  and give an action one entry. Remove an entry only when another path gives
  the user the same result, and check that it truly does: browser zoom scales
  the whole layout, so it does not replace text-only font scaling. A sole
  entry to a capability stays even when it is rarely used; whether it is used
  is for its users to say, not for the implementer to guess. Collapsing
  clutter alone does not simplify the workflow. Keep what the user would otherwise have to remember or guess:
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
  sample's origin. A variant needs a reason the reader can see. The same holds
  across views: a new chart-and-table view starts from the Inspector result
  review (`xic_inspector/rendering/assets/inspector.css`, shown in
  [Targeted review](user/targeted.md#看結果)) and reuses its text sizes, legend
  row and ruled, borderless table before adding a form of its own.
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
working controls and passing tests alone do not establish this.

Look first, then measure. Take a screenshot at the width the user works at and
read it as they would: the answer is the first thing seen, the chart or table
has the most area, and each label sits on what it names. Then operate every
control and watch the page while the values change. Measure computed sizes,
heights and positions at the supported widths to confirm what the look found; a
passing measurement confirms one property, not that the page reads well. When
surface or text styling changes, measure text contrast against the actual
surface directly behind it (not the page background) and verify computed colors
so unrelated tokens do not shift silently; hold copy, layout and weight fixed
and compare before/after at the same size.

A comment on one element is evidence of a principle. Name the principle,
inspect the rest of the view for the same problem and fix it in the same
change; a local annotation alone does not authorize a redesign beyond that
problem. When the layout itself is open, show the direction as a sketch or one
screenshot and build after the user picks.

## Styling And Themes

Workbench and Inspector choose style tokens by semantic role, not by current
color: warnings, selection, disabled controls and actions keep their own
meanings. If a role is missing, extend the owning style definitions and their
fallbacks instead of borrowing an unrelated token. Build hierarchy by stepping
surface lightness and dimming secondary text before adding borders, size or
font weight, while keeping secondary values readable for repeat lookup. Split
accent and status roles into stroke/mark tokens versus text-bearing fill tokens
so a vivid line color is not reused directly behind small text. Verify the
component in the themes and fallbacks the UI actually supports.
