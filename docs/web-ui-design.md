# Browser UI conventions

Factory's browser manager uses the shared settings categories and operation owners
from the terminal manager. Design around the user's next decision, with ordinary
actions completed directly and consequential changes reviewed explicitly.
Category names and order come from `browser_assets/settings-categories.json`,
consumed by `settings_catalog.py` and the browser. Creation may begin with the
Sandbox identity fields; its available categories and review retain the terminal
order. Keep Editor controls separate from the agent's browser tools.

Before implementing a form, inspect the native producer, validator and receiving
operation. Record the accepted fields and the owner of its saved baseline,
private input and background result. Review the normal, pending, failed and
interrupted states before adding controls. Reuse the native operation rather
than translating plausible field names or duplicating its settings compiler.

## Walk through each view

Start with a fresh browser profile. At each step, check that someone can tell
where they are, what will change and how to continue or go back. Try the same
task by keyboard. Capture the first screen, the result and any errors at
desktop, tablet and phone widths. Check the rendered controls against the
checklist below, including after the page updates.

| View | What to check |
| --- | --- |
| Launch | Open the printed link and the automatic tab independently. Reload each. A failed connection explains how to reconnect without showing an empty inventory. |
| Sandboxes | Find a sandbox by name or state. Open its saved client directly. Distinguish no matches from no sandboxes. |
| New sandbox | Name, agent and workspace come first. Browse sits beside the path and the option to create the folder sits below it. Back keeps the values. |
| Configure, Settings and Defaults | The active area stays visible. Show dependent controls only while relevant. Switch away and back to verify that inactive choices have no effect and edits survive. |
| Models and connections | Find the local port without expanding another panel. Distinguish saved keys from model choices. A late response cannot replace a newer choice. |
| Library and grouped choices | Search and page through long lists. The count and action labels make it clear which items a bulk action affects. Check hidden selections after clearing the filter. |
| Review and requests | Identify the target and consequences. Return to correct an answer without retyping other answers. Check the actual changes after applying. |
| Jobs and troubleshooting | Recognize the outcome and next action before opening diagnostics. Verify that dismissing an error leaves the result available and never retries a job. |

The [VirtualBox wizard](https://docs.oracle.com/en/virtualization/virtualbox/7.2/user/create-vm.html)
and [Azure portal](https://learn.microsoft.com/en-us/azure/virtual-machines/linux/quick-create-portal)
illustrate staged setup. Follow [W3C guidance on multi-page forms](https://www.w3.org/WAI/tutorials/forms/multi-page/)
for progress and [GOV.UK guidance on checking answers](https://design-system.service.gov.uk/patterns/check-answers/)
for editing from review.

## Anti-clutter checklist

Apply this to each affected web, terminal and command-line experience.
Check notices, menus and dialogs individually and together on the page.
A failed item blocks publication.

- [ ] **Name the task.** What does the user need to know now? What do they
  do next? Both answers must be obvious on first view.
- [ ] **Remove first.** For each line, link and control, ask what the user
  would lose without it. Remove duplicates, filler and irrelevant options.
  Keep useful references behind one clearly named control.
- [ ] **Check when there is nothing to do.** Remove the entire notice and
  its action when everything is current. For example, never show “0 of 2
  sandboxes have updates”. Keep failed checks visible. Verify first load,
  refresh and the moment the last update finishes.
- [ ] **Lead with the action.** Put the status beside the action or exact
  command. Show only instructions that fit this installation and selection.
  Keep a clear way back or a way to dismiss the notice.
- [ ] **Protect decisions.** Keep essential consequences, scope, errors
  and recovery visible before the user acts. Never hide a risk to save space.
- [ ] **Use ordinary words.** Match labels to the controls people will see.
  Prefer one short sentence. Use short steps when order matters.
- [ ] **Check the result.** At narrow and wide sizes, use the actual controls
  with the keyboard. Check initial, expanded, busy, failure and retry states
  where applicable. Verify that updates do not reopen dismissed content or
  lose work. Record what was visible before opening details.

- [ ] **Make commands stand out.** Give each command its own line. On the
  web, use a contrasting code surface with a copy button. Check the actual
  contrast, keyboard focus, copied text and manual fallback on a phone and
  desktop. Keep explanations and shell prompts out of the copied text.
- [ ] **Check the destination.** Follow the link or open the disclosure.
  Its first content must answer the question on the label. Remove generic
  caveats and unrelated actions from both the notice and its details.

**Example — an update is available.** Show the new version, the install
command and how to reopen the manager. **Release notes** goes straight to
that version’s changes. A reminder about sandbox containers and five links
fail this check even behind a disclosure. Keep comparisons and older releases
under **Updates and releases** below the sandbox list.

**Example — two stopped sandboxes.** Show each sandbox once, already
selected for the recommended update. Keep separate workspace updates in
the sandbox details. Skip search controls for a short list. Warn about
interruptions only for selected services that could be running.

## Mandatory change checklist

These are hard gates for every affected browser view. Assess UI impact for every
change. Record the applicable items and their source-review and rendered-check
evidence before calling the change complete. Reuse evidence for unchanged
behavior; do not start unrelated checks or add CI work. A genuinely inapplicable
item needs a concrete reason.

Only the repository owner's explicit prior permission naming the gate and scope
can authorize an exception. An agent, reviewer, successful build or deadline
cannot authorize a bypass. Fix a failed gate; do not weaken its assertion.

- [ ] **Choose the correct collection control.** Repeated jobs, packages, skills,
  providers, profiles, results and other records use compact rows, lists or
  tables. Expanded record cards, equal-height tiles and repeated full-detail
  panels are forbidden. Grouped configuration panels are for editing related
  controls, not for displaying each collection record.
- [ ] **Pass the [anti-clutter checklist](#anti-clutter-checklist).**
- [ ] **Keep the current decision clear.** Show selected or configured items and
  the controls needed for the current task. Put other providers, inactive feature
  configuration, advanced choices and reference text behind a clearly named Add,
  Configure or disclosure control. Check every view and menu against its terminal
  counterpart. Opening a group must not expose every unused alternative. Preserve
  drafts and selections when hiding content; retain required consequences and
  errors beside the choice that needs them.
- [ ] **Reveal action errors.** A failed Review or other explicit form action
  brings its error into view and moves keyboard focus to it, including repeated
  identical failures. Never leave the only feedback above the viewport. Preserve
  the draft, the actual diagnostic and a useful next step. Passive refresh and
  autosave must not repeatedly move focus while the user is editing.
- [ ] **Make status immediately clear.** Each job and step shows a distinct icon
  and plain-language label, with color as additional information: green check
  **Completed**, progress **Running**, clock **Queued**, red cross **Failed**,
  amber warning **Failed** when effects are unknown, and distinct **Cancelled**.
  Preserve the uncertain internal outcome, distinct warning icon/filter and a
  plain explanation in Details; never replay it on polling. Unknown status
  must never look successful. A status indicator is not an editable checkbox.
- [ ] **Keep the default view compact.** Use 14–16 px body text and 24–32 px page
  titles. Ordinary desktop collection rows target 48–56 px, with at most 12 px
  vertical cell padding. Legitimate wrapping may increase a row's height; do
  not clip essential status or actions. Eight ordinary Jobs rows must fit in a
  1440×900 viewport at 100% zoom. Do not use fixed card heights, large empty
  margins or oversized controls to fill the viewport.
- [ ] **Show details on demand.** Steps, diagnostics, references, full descriptions
  and source locations stay in a user-opened details view. Preserve every native
  result and action there. Opening or polling a list must not open every record,
  move focus, initiate actions or repeat uncertain operations.
- [ ] **Keep dialog exits visible.** Use a bounded dialog with a persistent title
  and Close or Cancel control outside its independently scrolling body. Never
  require scrolling back to find the only exit. Check long content at top, middle
  and bottom, keyboard dismissal, focus containment and return, and all supported
  widths. Native dialog semantics alone do not establish a usable layout.
- [ ] **Make notifications dismissible.** Nonblocking operation/error notices
  have a visible, accessible Close control and a concise next action. Dismissal
  hides presentation without deleting saved results, diagnostics, drafts or retry
  receipts, acknowledging success, cancelling work or replaying an operation.
  Polling must not restore an unchanged dismissed notice.
- [ ] **Support collections that grow.** Provide search, useful filters, result
  counts and bounded pages. Filtering and refreshing preserve drafts, selections
  and pending operations. Empty, loading, failed and stale states are distinct;
  a failed refresh keeps the last known records.
- [ ] **Preserve hierarchy and semantics.** Retain terminal category names and
  order. Use attached tabs for peer views, verb-led buttons for actions and
  disclosures for optional content. Keep labels, controls, status and help
  together. Separators must not divide related content. Render titles once.
  Keep subgroup headings smaller than their parent. Place dependent options
  directly beneath the choice that reveals them, visibly indented. Check that
  switching the parent off excludes those options from review and execution.
- [ ] **Bound controls and align actions.** Field width reflects expected content.
  Use responsive related columns and stack them on narrow screens. Keep actions
  together, secondary actions left and the primary action right in footers.
  Use the shared panel and footer structures; no stranded middle button or
  overlapping actions, content, host notices or focus rings.
- [ ] **Preserve work and ownership.** Navigation, collapse, failure, cancellation,
  polling and late replies retain user edits and completed results. Selection
  stays bound to its record ID. Stale details cannot execute actions against a
  missing or replaced target. Only explicit user actions discard content.
- [ ] **Review the actual contracts before testing.** Check native field names,
  statuses, producers, receivers and shared DOM/style contracts before coding.
  Review the resulting code before running focused checks. Update affected
  existing fixture navigation without dropping its behavioral assertions.
- [ ] **Inspect the built result.** Exercise the real entry point at desktop,
  tablet and narrow widths with long content, multiple records, relevant states
  and keyboard use. Check current positive rectangles, row density, visible
  status, containment, details focus return and footer clearance. A build,
  screenshot alone or CSS-string assertion does not satisfy this gate.

Feedback steers the complete assignment. It never authorizes leaving other
agreed implementation or verification unfinished. Keep remaining work active
until it is finished and tested or the owner explicitly changes the scope.

## Conventions

- Use buttons with verbs for actions. **Add provider…** opens a choice of
  providers and then their editable controls. Move focus into the new group and
  preserve its draft when navigating. A disclosure reveals content; it must not
  masquerade as an action or expose an unimplemented placeholder.
- Use attached tabs for peer views in the same context, such as Library's
  categories. Implement tablist/tab/tabpanel relationships and roving keyboard
  focus. Use manual Enter/Space activation when switching can save a draft or
  load data; arrows and Home/End move focus without starting work.
- Use compact tables or lists for collections people scan and compare. Do not
  turn each skill or package description into a large equal-height card. Add
  search, result counts and bounded pages when the collection can grow. Keep
  errors visible in the list. Put complete descriptions and source/location/
  revision metadata in an accessible details dialog with reliable focus return.
- Keep ordinary startup direct. Launching with `--web-ui` opens the manager;
  browser authentication does not need a dedicated settings screen. Surface
  available application updates with their native terminal command, without
  an extra confirmation page for reading that notice.
- Keep controls, their status and help in one semantic group. Use space between
  groups and padding within a group. A separator may distinguish independent
  sections or destructive menu actions; it must not cut through related help.
  Use the shared `settings-panel` surface for setup and review groups that are
  not disclosures. A `form-section` alone provides no panel styling. Style
  definition lists explicitly so labels and values remain distinct.
- Use the shared compact type scale: 14–16 px body text and 24–32 px page titles.
  Size short fields for their expected contents. Keep related desktop fields on
  one row and stack them at narrow widths. Long descriptions and paths wrap.
- Keep optional setup in named accordions with current-value summaries. Leave
  essential setup visible. Collapsing must preserve edits. Render each section
  title once. Use a distinct dark panel body, neutral grey header background and
  gold side accent, with a border and internal padding to keep controls grouped.
  Preserve the same header identity when collapsed and expanded.
- Put secondary row actions in a bounded popover that does not change table
  geometry. Support keyboard opening, arrows, Home/End, Escape and outside
  dismissal. Keep its focus ring visible and restore focus on dismissal.
- Keep row actions inside their row or its bounded menu. In persistent footers, keep secondary
  actions together at the left and the primary action at the right. Status text
  sits alongside them on desktop and above them when space is limited. Reserve
  enough scroll space for the actual footer height.
  Reuse the footer's existing markup as well as its class: responsive
  `lifecycle-actions` rules expect direct button children. An extra wrapper must
  not bypass button wrapping or minimum-width rules.
- **Open** uses the saved client. A deliberate new click after a finished failed
  attempt starts a new attempt; an active job or a lost reply is reconciled with
  its original receipt, and background polling never retries an operation. A browser editor opens directly, starting it if
  needed; a terminal client shows its exact native launch command.
  Show progress on the initiating control and actionable errors nearby. Keep
  diagnostics in Troubleshooting and completed operations in Jobs.

Review the code before running focused boundary checks. Reuse retained evidence
for unchanged native behavior; run integrated checks against the final candidate.
Use the real entry point for rendered checks, with long names and descriptions,
multiple records, keyboard use, desktop/tablet/narrow widths and affected pending
or failed states. `tests/manager_geometry.py` checks current action rectangles,
containment, non-overlap and footer alignment. The layout fixture also verifies
that adding a provider reaches the native compiler and preserves existing entries.
Run the commands in [TESTING.md](../TESTING.md); a build alone is insufficient.

These conventions apply the distinction between [buttons for actions](https://design-system.service.gov.uk/components/button/),
[details for optional help](https://design-system.service.gov.uk/components/details/)
and [accordions for related configuration](https://www.carbondesignsystem.com/building-blocks/core/components/accordion/guidelines).
Tabs follow the [WAI keyboard and semantic pattern](https://www.w3.org/WAI/ARIA/apg/patterns/tabs/)
and [Carbon's related-content guidance](https://www.carbondesignsystem.com/building-blocks/core/components/tabs/guidelines).
Collection layouts use [data-table guidance](https://www.carbondesignsystem.com/building-blocks/core/components/data-table/guidelines)
for scanning resources, search, pagination and progressive disclosure.
Statuses follow [Carbon's icon and label guidance](https://www.carbondesignsystem.com/building-blocks/core/patterns/status-indicators)
and the [GOV.UK task list's explicit status presentation](https://design-system.service.gov.uk/components/task-list/).
Factory retains its own typography, colors and application layout.

Dialog interaction follows [WAI's modal-dialog pattern](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/)
and [Carbon's dialog structure](https://www.carbondesignsystem.com/building-blocks/core/components/modal/guidelines).
Keep the title and exit controls outside the scrolling body while retaining
Factory's compact type and spacing. Action feedback follows
[Carbon's notification guidance](https://www.carbondesignsystem.com/building-blocks/core/components/notification/guidelines):
use concise messages, an explicit next action and a dismissal control; retain
full operation details in Jobs.

Form errors follow the [GOV.UK error-summary guidance](https://design-system.service.gov.uk/components/error-summary/):
bring the error into view and focus it after an unsuccessful submission, including
a repeated attempt. Keep optional configuration behind explicit choices, following
[Carbon's form guidance](https://www.carbondesignsystem.com/building-blocks/core/patterns/forms).
