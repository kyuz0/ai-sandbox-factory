# Browser UI conventions

Factory's browser manager uses the shared settings categories and operation owners
from the terminal manager. Design around the user's next decision, with ordinary
actions completed directly and consequential changes reviewed explicitly.

- Use buttons with verbs for actions. **Add provider…** opens a choice of
  providers and then their editable controls. Move focus into the new group and
  preserve its draft when navigating. A disclosure reveals content; it must not
  masquerade as an action or expose an unimplemented placeholder.
- Keep controls, their status and help in one semantic group. Use space between
  groups and padding within a group. A separator may distinguish independent
  sections or destructive menu actions; it must not cut through related help.
- Use the shared compact type scale: 14–16 px body text and 24–32 px page titles.
  Size short fields for their expected contents. Keep related desktop fields on
  one row and stack them at narrow widths. Long descriptions and paths wrap.
- Keep optional setup in named accordions with current-value summaries. Leave
  essential setup visible. Collapsing must preserve edits. Render each section
  title once.
- Put secondary row actions in a bounded popover that does not change table
  geometry. Support keyboard opening, arrows, Home/End, Escape and outside
  dismissal. Keep its focus ring visible and restore focus on dismissal.
- Keep card actions inside their card. In persistent footers, keep secondary
  actions together at the left and the primary action at the right. Status text
  sits alongside them on desktop and above them when space is limited. Reserve
  enough scroll space for the actual footer height.
- **Open** opens the saved browser editor directly, starting it if needed.
  Show progress on the initiating control and actionable errors nearby. Keep
  diagnostics in Troubleshooting and completed operations in Jobs.

Use the real entry point for rendered checks, with long names and descriptions,
multiple records, keyboard use, desktop/tablet/narrow widths and affected pending
or failed states. `tests/manager_geometry.py` checks current action rectangles,
containment, non-overlap and footer alignment. The layout fixture also verifies
that adding a provider reaches the native compiler and preserves existing entries.
Run the commands in [TESTING.md](../TESTING.md); a build alone is insufficient.

These conventions apply the distinction between [buttons for actions](https://design-system.service.gov.uk/components/button/),
[details for optional help](https://design-system.service.gov.uk/components/details/)
and [accordions for related configuration](https://www.carbondesignsystem.com/building-blocks/core/components/accordion/guidelines).
Factory retains its own typography, colors and application layout.
