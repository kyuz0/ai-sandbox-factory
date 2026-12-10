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
- Keep card actions inside their card. In persistent footers, keep secondary
  actions together at the left and the primary action at the right. Status text
  sits alongside them on desktop and above them when space is limited. Reserve
  enough scroll space for the actual footer height.
  Reuse the footer's existing markup as well as its class: responsive
  `lifecycle-actions` rules expect direct button children. An extra wrapper must
  not bypass button wrapping or minimum-width rules.
- **Open** uses the saved client. A browser editor opens directly, starting it if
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
Factory retains its own typography, colors and application layout.
