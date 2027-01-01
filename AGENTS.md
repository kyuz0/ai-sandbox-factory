# Agent guide

AI Sandbox Factory manages Pi, Codex, Claude Code and Antigravity sandboxes with a Python CLI and Textual UI. FrostPi provides the Pi browser editor.
Read `README.md` and `TESTING.md`. For package work, use `docs/profiles.md`,
`docs/providers.md` and the runnable `examples/`.

## Publication blocker — cognitive overload

Every screen, menu, notice, dialog and CLI response must pass the
[anti-clutter checklist](docs/web-ui-design.md#anti-clutter-checklist).
Verify the rendered experience before handoff or publication. If the user
must scan past secondary information to find the point or the next action,
simplify and retest. Passing functional tests cannot waive this requirement.

Apply the same test to expanded help and generated releases. **Release notes**
must open the changes for that version directly. Keep generic upgrade advice
in the guide. Give runnable commands their own high-contrast, selectable
code block with a copy control on the web. Verify the destination and copy
the exact command from a narrow screen. A monospace word buried in a
sentence or a disclosure full of unrelated links fails this check.

## Preparing a PR or release

Use plain language. Lead with the change users will notice. Give any steps
as short bullets in the order people take them. Keep technical references
at the end. Read the generated introduction and highlights together and
remove repetition.

1. Write a PR title that tells users what changes. GitHub lists merged PR
   titles in the release notes. The PR body is not copied into the release.
2. If users need to act or consider a change, update the
   [upgrade guide](docs/usage.md#update-factory-and-sandboxes) in the same PR.
   Say who is affected, what to do before or after updating, where to do it
   and what happens if they wait. Separate required steps from optional
   features. Keep advice needed by people skipping releases. Don't invent
   instructions for routine updates.
3. Before release, review the entire range since the previous stable Factory
   tag, including changes outside PRs. Prepare a short user-facing summary
   and highlight any prerequisites. Distinguish upgrading Factory from
   applying container updates. Use the actual sandbox review for restart,
   data and sign-in effects. Follow the [release gates](TESTING.md#release-gates).
4. On publication, check the exact tag's release page, guide link, PR range
   and attached image evidence. Add any missing highlights to that release,
   retaining generated links and existing edits. Verify the installed clients
   can reopen the notes. Never publish merely to test these links.

## Native Hermes tools

HARD GATE — preserve Hermes's standard tools, backends and approvals inside
the Factory container. Do not route Hermes through Pi's command runner or
replace native tools with Factory equivalents. Verify actual commands, file
operations and a browser interaction through Hermes. Tool names, Webapp
startup and provider search alone cannot demonstrate these capabilities.

## Conversation and cache integrity

HARD GATE — freeze Factory's system instructions at the start of a chat.
Never rewrite an existing chat's system prefix or prior turns for a settings
change, reconnect, reload or attachment. Never append full sandbox guidance
to user messages, history, replay sidecars or per-turn hooks. Use only a
short, necessary change notice on new input. Preserve the user's words and
attachments in the transcript. Before shipping prompt changes, inspect real
serialized multi-turn requests, including text, images, unchanged settings,
a restriction change and resume. Verify the original prefix, absence of
duplicate instructions, and clean display. An assistant reply alone is
insufficient. Discuss any exception with the owner before implementation.

## Task completion

HARD GATE — verify every changed workflow from the user's seat. For first
use, start with a fresh installation and create a disposable sandbox through
the shipped interface. Follow the instructions the user sees, with the same
account, permissions and defaults. Exercise each affected entry point, the
reported failure and recovery. Verify the actual result and reopen to check
that saved choices persist.

Use `podman exec`, direct API calls, mocks and prepared configuration for
debugging and component tests only. They cannot stand in for a user action
or establish end-to-end success. After debugging, repeat the full workflow
from a clean starting state without privileged preparation or intervention.

HARD GATE — a release test must reproduce the user's path from a clean
installation. Select the shipped preset in the actual client and perform the
task through the agent with the normal permissions. Verify the result, not
just the agent's reply. A hand-written allowlist, extra grants, preconfigured
services, a direct shell or an alternate client can isolate a fault during
diagnosis only. If any was needed, record the user workflow as failed. Fix
the product and repeat from scratch before counting it as passed. For a
Scratch VM, verify the agent request, SSH, a real Docker Hub pull, an npm
fetch and the running service with Developer sites selected. Also check a
denied destination and recovery through the normal permission workflow.

For example, test a profile's first model selection in FrostPi with no prior
profile selection. Verify the offered default against Pi's active model, try
both accepting it and choosing an alternative, and confirm which model
actually receives the request. A container self-check and a separate sandbox
permissions test cannot establish that the two work together.

Record the starting state, interface, permissions, user actions and observed
results. If a required step fails, is skipped or needs an undocumented
workaround, report the workflow as unverified. Do not mark it complete,
commit, push, merge or release until it passes.

HARD GATE — before release, run `tests/browser_manager_startup.py` against
the installed package. Open the desktop and printed links independently in
fresh browser contexts, load inventory, reload and open New sandbox. Verify
that replay fails and a new manual link works. Serving files alone cannot pass.

HARD GATE — no commit or push before the basic user workflows have passed
locally through their actual entry points. Exercise New, Start, Open from both
stopped and running states with the saved client, save Settings, Stop and Delete
using owned disposable fixtures. Test the shipped browser controls and fresh
worker subprocesses with their real startup, admission and result handoffs.
Direct calls to already-imported worker functions, mocked lifecycle operations,
module imports, builds and remote CI do not satisfy this gate. Preserve user
sandboxes and data; never use them as disposable test fixtures. Record the exact
source and completed results before committing. Only the owner's explicit prior
permission naming this gate and scope can waive it; no agent may bypass it.

HARD GATE — finish the complete assigned scope. Feedback, corrections and new
questions steer ongoing work; they never authorize abandoning, silently
deferring or marking unfinished implementation or verification complete. Keep
every unfinished item and its remaining checks active. Continue until all
assigned requirements are implemented and tested, unless the owner explicitly
orders a stop or changes the scope. Record specific external blockers and
continue unaffected work. Do not turn feedback into a side project that replaces
the assignment. Only the owner's explicit instruction can waive this completion
gate; an agent, reviewer, time estimate or quota assumption cannot waive it.

Keep an explicit list of assigned tasks and their remaining checks. A new question
or side task does not cancel unfinished work: answer briefly, record follow-up work,
and finish the active task unless the user explicitly changes priorities. Before
moving on, complete the authorized implementation, relevant tests, documentation
and local commit. If blocked, state the specific blocker and what remains. Never
report a diagnosis or proposed fix as completed implementation. Keep publication
and user-environment changes subject to the user's current authorization.

Before an experiment, identify the unresolved question and check the source,
existing tests and retained results. Reuse evidence for unchanged behavior.
Test the new integration boundary instead of rediscovering a known restriction.

## Public repository

HARD GATE — this repository is public. Review every staged file and commit message
as material that will be published. Permission to research or experiment does not
authorize publishing internal notes.

Commit maintained product code, reusable tests and documentation needed by users
or future maintainers. Put test helpers under `tests/` and use synthetic data.
Keep private research notes, advisor discussions, experiment chronology, raw logs,
conversation transcripts, account details and credentials outside this checkout.
Retain a design explanation only when it is necessary for maintenance and has been
written for public readers. Remove obsolete experiments instead of publishing
them as an archive. Check new and generated files explicitly before every push;
a folder called `research/` or a temporary branch does not make publication private.

## Code map

Implementation and shipped assets live in `ai_sandbox_factory/`:

- `sandbox.py`: lifecycle, ownership, immutable snapshots and image identities.
- `folders.py` and `folders_ui.py`: validated host mounts, starting directory and shared folder controls.
- `sandbox_tui.py`: terminal forms; `sandbox_options.py`: shared validation.
- `operations.py`: shared non-UI workflows. `cli_lifecycle.py` supervises foreground jobs;
  `cli_management.py` and `cli_models.py` adapt commands to those operations.
- `settings_projection.py` defines which saved settings can be copied or exported.
  `settings_transfer.py` exports and reviews them. `settings_archive.py` owns ZIP
  verification and staging, and `frozen_inputs.py` validates the included packages and rules.
- `communications.py` and `communications_ui.py`: optional channel tools and private credential configuration.
- `web_access.py`: search modes, provider settings and reusable private keys; `network_groups.py`: trusted category updates and gateway rules.
- `updates.py`: GitHub tags, installed version and pipx upgrade detection.
- `container_updates.py` and `container_update_apply.py`: applied image versions,
  shared CLI/TUI update plans and selective container replacement.
- `editor_settings.py` and `editor_ui.py`: client choice, private connection settings and shared controls.
- `browser_editor.py` and `containers/editor/launch.py`: code-server, browser connections and process supervision.
- `host_platform.py`: WSL/macOS adapters, Podman Machine checks and host browser launching.
- `browser_viewer.py`: authenticated loopback viewer and container-bound lifetime.
- `registry.py`: Git/local packages, revisions and installation.
- `model_providers.py` and `providers/`: provider image layer and container runner.
- `hosted_models.py`, `models_ui.py`, `providers/hosted-models.mjs`: native Pi hosted-provider setup and model selection.
- `inference.py`, `containers/inference/`: credential companion, fixed routes and streaming proxy.
- `connectors/builtin/` holds one folder per built-in service. SSH & Git and AWS provide settings and agent instructions. Azure and Google Cloud contain only metadata for the planned services.
- `connector_fields.py` provides the shared list for creation and Settings. `connector_dialogs.py` edits installed service grants. `connector_settings.py` applies changes. See [the connector author guide](docs/connectors.md).
- `sandbox_advisors.py`, `sandbox_ssh.py` and `aws_access.py` manage their credential companions.
- `repository_ui.py`: SSH repository setup and public-key controls; repository permissions are enforced by the Git server.
- `repositories.py` and `repositories_ui.py`: shared GitHub/GitLab declarations and terminal controls.
  `repository_access.py` manages their credential companion; its Git transport and finite API
  live in `connectors/companion/`, with the workspace client in `containers/dev/cli-tools/`.
- `advisor_credentials.py`, `advisors_ui.py`: explicit host sign-in copies and advisor selection.
- `containers/`: images, bootstrap and extension pins; `profiles/base/`: generic profile.

The root `sandbox.py` is a checkout convenience wrapper. The installed command
is `ai-sandbox-factory`; `python -m ai_sandbox_factory` is equivalent.
The distribution and command are `ai-sandbox-factory`. The old command and module
are maintained by the separate migration launcher in `kyuz0/pi-sandbox-factory`.
Host data uses `ai-sandbox-factory` folders. Keep existing container, volume,
protocol and keyring identifiers unchanged; they preserve live environments.

## Design

HARD GATE — put the next action where the user discovers the need for it.
An Updates screen must let users update an item or review a batch there,
then review application to affected sandboxes without hunting through other
tabs. Distinguish checking, installing in the Library and changing a sandbox.
Explain unavailable actions and how to recover. Test from the visible notice
through the actual action and verified result, including cancellation and
failure. Seeing a status or testing a separate command is insufficient.

HARD GATE — an authorized stop, reset or deletion closes that VM's SSH
sessions and previews automatically. Never require the owner or a delegated
agent to disconnect clients first. Test with active connections and verify
the final VM and disk state. Preserve authorization and ownership checks.

Do not impose restrictions without a functional or security requirement.
Support legitimate use cases through the existing review and enforcement
path. For example, an exact IP address and port can identify a development
server just as precisely as a hostname and port. Preserve that scope through
validation, approval and gateway enforcement. Explain any necessary limitation
and test both the supported case and the boundary it protects.

HARD GATE — preserve user work and follow explicit user intent. Cancellation,
failures, retries, navigation, updates and restarts must not silently discard
user-authored prompts, queued or steering input, unsaved edits, attachments,
workspace files or saved conversations. Retain interrupted and uncertain work in
a recoverable form; do not automatically repeat uncertain operations. Deletion
requires an explicit user action naming the content to remove. Tests must enforce
these guarantees through the affected failure and interruption boundaries.
Weakening this contract, removing its regression coverage or bypassing its
required checks requires the repository owner's specific approval; general authorization to
fix, merge or release is insufficient.

Disposable test sandboxes and their uniquely owned test containers, volumes and
files are authorized for automatic cleanup without another approval request.
Verify fixture identity, operation ownership and shared mounts before removal;
preserve unrelated resources and any work still in progress.

HARD GATE — FrostPi product features must work independently of Factory and be
designed for upstream FrostPi. Factory may configure them through their supported
settings or public interfaces; it must not supply a required recorder, broker,
authentication service or other feature runtime. Keep Factory deployment adapters
separate from FrostPi's implementation. Reuse FrostPi's existing owners and keep
integration points small instead of introducing a general extension framework.
Validate the feature in standalone FrostPi without Factory before claiming it
works; a Factory-only integration test cannot establish this boundary.
In Factory deployments, route speech-to-text through the existing inference
companion and gateway, with only the selected transcription operation enabled.
Configure FrostPi's standard endpoint; never pass upstream credentials to its
editor container or browser, or introduce a second inference proxy.

HARD GATE — verify the first-use flow from the installed web manager. Choose
the agent and workspace first. Keep the create-folder switch under the path.
Local model ports must be visible in the next step without opening another
panel. Verify selection with and without a filter, preserving hidden choices.
Exercise local provider discovery and Open from a private wheel installation.

HARD GATE — visually separate unrelated controls and settings groups. Use margins
between semantic groups and padding within each group. Keep help text with the
control it explains; the next setting must not appear attached to that help text.
Preserve these boundaries in collapsed and expanded views, and check rendered
layouts at the supported terminal sizes.

HARD GATE — users must see the primary action and a way back as soon as a
review opens. Keep both visible and reachable while scrolling and using the
keyboard. Never make users hunt for buttons below the fold or rely solely on
a bar fixed to the bottom of a window that may extend below the desktop.
Check real button bounds and hit targets on short, narrow and desktop layouts,
including an oversized browser window with only its upper portion visible.

HARD GATE — apply established accessible interaction patterns to every browser
component and consult the relevant primary design-system guidance before editing
it. Dialog titles and Close or Cancel controls must remain visible while long
content scrolls independently. Scrolling the whole dialog so its only exit leaves
the viewport is forbidden. Exercise top, middle and bottom scroll positions,
keyboard dismissal and focus return at desktop, tablet and narrow widths.
Nonblocking action/error notifications must have an accessible dismiss control.
Dismissal hides the notice only: retain jobs, diagnostics, drafts, receipts and
uncertain-operation safeguards. Do not revive a dismissed unchanged notice on
polling. No commit or push may contain these forbidden patterns; only the owner's
explicit prior permission naming this gate and scope may authorize an exception.

HARD GATE — browser interfaces must use compact, consistent typography and
content-sized controls. Use the shared type scale (14–16 px body text and
24–32 px page titles), bounded short inputs and responsive columns for related
fields. Keep optional configuration in named disclosures with current-value
summaries; preserve edits when collapsed. Do not repeat a section title inside
itself. Secondary actions belong in a bounded, keyboard-accessible popover,
never an inline expansion that changes table geometry. Action groups must fit
their row, details view or footer; secondary actions align left and the main
action right.
Status text must not strand buttons between those groups. Use plain language
for messages. Label unsuccessful stopped jobs Failed; preserve uncertain effects
in the native outcome and explain them in Details. An explicit Open click after
a finished failure starts a new attempt; active or unconfirmed submissions keep
their exact identity, and polling never repeats an operation. Open should open the
saved client directly, with progress and actionable errors. Reserve confirmation
and full consequence reviews for decisions that require them; keep container
identifiers and diagnostics in Troubleshooting.
Use buttons for actions such as Add provider; disclosures only reveal existing
content or contextual help. Adding an item must expose its editable controls,
move keyboard focus into that group and retain its draft through navigation.
Keep a provider's controls and help together; use spacing between groups rather
than horizontal rules through related content.
Use tabs for related peer content views, with a visibly attached content panel,
selected state, keyboard navigation and accessible tab/panel relationships.
Reserve buttons for actions and links for navigation. Use compact lists or tables
for collections users scan, search or compare; do not turn long descriptions into
walls of equal-height cards. Growing collections need search, result counts and
bounded paging. Keep descriptions, source URLs, local paths and revision details
available through an accessible Details dialog or expansion. Filtering, paging
and closing details must preserve drafts, selections and pending operations.
Settings accordions use distinct bordered panel surfaces, padded contents and a
neutral grey header background with a gold side accent so their titles and boundaries remain clear in both
collapsed and expanded states. Retain compact type, visible focus and summaries;
do not return to bare separator lines between ungrouped fields.
Use `browser_assets/settings-categories.json` for category names and ordering in
terminal and browser forms. The Sandbox identity preamble may precede categories;
the available categories must retain their shared relative order in creation,
editing and review. Do not introduce a separately ordered frontend list.
For every changed browser component, exercise its real entry point with realistic
long content, multiple records, desktop/tablet/narrow widths, keyboard operation
and the affected loading/error states. Check current rectangles for containment,
non-overlap, menu dismissal and footer clearance. Use shared geometry checks;
do not replace rendered evidence with CSS-string assertions or a successful build.

HARD GATE — assess UI impact for every change and pass every applicable item in
the [mandatory UI checklist](docs/web-ui-design.md#mandatory-change-checklist)
for every affected view before reporting completion or publishing. Repeated
records MUST use compact lists or tables, including Jobs; expanded record cards
are forbidden. Job and step status must be immediately recognizable through
an icon and plain-language text as well as color. Completed work uses a green
check; failed, running, queued, uncertain and cancelled work remain distinct.
Only the owner's explicit prior permission naming the gate and affected scope
can authorize an exception. Agent judgment, model reviews, passing builds,
deadlines and general release authorization cannot waive these gates. A failed
item requires a fix, not a weaker assertion. Record evidence for passed items
and a concrete reason for genuinely inapplicable items; inapplicability is not
an exception. Use focused local checks and existing verification. Do not add CI
jobs, broaden campaigns or invent infrastructure to enforce this checklist.

HARD GATE — preserve information hierarchy across interfaces and iterations.
Keep or improve existing sections, subcategories, ordering and group selection;
never flatten an organised control without the user's explicit consent and a
concrete reason. Share grouping metadata across the TUI and browser. Grouped
choices need visible group names and select-all/clear-all controls, with tests
for partial selection, filtering and preserved drafts.
Compile combined forms against one saved baseline and merge their deltas, including
removals. An unchanged snapshot must not overwrite another section's edit. Keep
required membership alongside connector operation changes even when it is unchanged.
Review the combined operation's actual effects, including imports alongside settings
that normally save without replacement. Exercise public preview and Apply together;
accepting a combination in one must not route it to a single-section-only handler.

Profiles provide tools, skills and instructions. Providers configure models.
Neither requires a new launcher branch for a particular company or use case.
Keep private providers and specialist profiles outside this application. A plugin
repository can contain several packages, each installed with `--subdir`.

Keep service-specific options together under Connectors during creation and in Settings. For example, the Git commit author belongs with SSH & Git even when no SSH destinations are configured. Derive agent instructions from the saved grants. Never include tokens, private keys or host sign-in paths. Test the enforced permissions separately from the prompt.

Repository tokens stay in each sandbox's private companion volume. Bind Git and
API requests to its configured project; never expose a credential-forwarding proxy.
Read-only grants reject writes in the companion. Branch prefixes are agent guidance;
branch/tag protection and bypass rights are enforced by the hosting service.
Test authenticated actions through the installed client and actual companion as
well as transport tests; opening token setup or listing saved tokens is insufficient.

Git authentication happens on the host. Managed inference credentials stay in a
separate companion volume; never send them to provider adapters, Pi configuration,
environment variables or editor containers. Adapters with an `inference` declaration
receive a proxy endpoint and placeholder. Profiles and adapters are trusted executable
packages; the registry is not a security sandbox. Saved sandboxes use snapshots, not mutable
registry directories. Failed updates must preserve the running environment.

Container update notices compare applied builds with the installed Factory
recipes. Preparing an image must not clear an update notice. Keep one plan for
status, review and execution; custom profiles remain owner-maintained. Check
the actual containers and mounted build record before claiming a version is
applied, and preserve unrelated containers during selective updates.
Record recipes when containers are created: different recipes can produce the
same image bytes. Compare every consumer of a shared image role; a newer peer
must not hide an older container's update.

Keep the inner command sandbox, outer container, gateway and credential companions
separate. Approval never grants host access. Automatic approval returns failures
to Pi without a human dialog; assisted mode enables human fallback.
`ask_user_question` goes directly to the user without reviewer authorization.
Settings-request capabilities stay bound to the saved sandbox instance, engine
and Factory state root. Keep approval authority on the host. Bind each approval
to the exact request, normalized operation and reviewed settings revision.
Reconcile the restored workspace's request capabilities after rollback,
including when it stays stopped. Force a failure after replacement registration
and verify its previous capabilities before restarting or retrying. An
acknowledged token withdrawal proves revocation only; completing rollback
also needs the current helper probe. Distinguish an absent prior workspace from
an unaffected workspace when reconciling authority. Take
lifecycle and job ownership before claiming it. Preserve a separate durable job
receipt through worker failure and browser-job rotation. Test managed-volume
initialization on new roots and roots already owned by the service during
replacement. Keep any required ownership capabilities on the initializer only.
Publish terminal request outcomes after releasing lifecycle and job ownership.
Serialize finalizers for the exact request and job; recheck the receiver before
taking lifecycle, freeze the destination and decision under ownership, then
deliver after release. The designated worker must retain delivery responsibility
if a status reader abandons recovery. Force a receiver commit with its reply
still gated, race another finalizer, and review the next request on its first
attempt. Stale rejection must preserve a newer review; unrelated active work
must still retain its lifecycle protection.
Treat only explicit lock contention as busy; unsafe runtime directories and
invalid inherited descriptors must retain their diagnostics. Finalizers check
the current enrollment and active/latest slot before contacting an old instance
or acquiring lifecycle ownership for a superseded request.
Treat the agent's reason as plain text and test a permitted request alongside
forged decisions and stale reviews.
Persist registration attempts before sending them: a lost reply or unfinished
setup is not proof that no capability exists. Test deletion both before registration
and after a registered token's reply is lost. An unreadable sibling makes shared
ownership uncertain; preserve its records and shared storage while allowing
healthy sandboxes and exact-instance revocation to work. Fsync private staged
receipts before replacing the previous file. Test stale worker callbacks after a
terminal result so they cannot overwrite it or repeat its operation.
Necessary credential use for the user's requested service workflow is ordinary
operation, including private same-service session handoff. Preserve contextual
review and later user clarification; never substitute a blanket credential-use
deny. Test legitimate authentication alongside unrelated harvesting, printing
and exfiltration denials.

Check the complete guidance chain: generated agent instructions, tool guidance,
reviewer policy and displayed decision. A later explicit clarification remains
user evidence after an earlier denial. Preserve the reviewer’s outcome and
reason; needing more information is not a policy denial. Pair each credential
matcher regression with permitted authentication or public metadata and actual
secret disclosure. Quoted documentation is not an executed upload.

Search defaults and sandbox copies must keep credentials separate from options.
Match keys to both provider and endpoint; a copy without keys must not inherit
workstation defaults. Full configuration copies reuse package snapshots, with fresh
workspace selection and private state; never copy credential paths or seed homes.
Exercise fallback and Only-provider behavior in both clients.

Preserve workspace files and private home state. Model discovery
must work before a Pi session exists and allow opening the editor while offline.
Extra folders use `/mnt/<name>` and default to read-only. The starting directory
is relative to `/workspace` and applies at launch. Keep mount validation, inner
write roots, native tool permissions and agent context derived from the same
folder configuration. The managed global `AGENTS.md` block adds context without
replacing project instructions. Folder grants never become workstation defaults.
Keep the UI usable at 80×24. Test the shipped FrostPi webview and standalone Pi for bootstrap or
extension changes, not just mocked APIs. Never restart a user's sandbox to test.

Host-specific behavior belongs in `host_platform.py`. Windows runs inside WSL2;
macOS uses a local rootless Podman Machine. Keep native Linux routing unchanged.
Use container architecture for binary downloads, not the Python host architecture.
Browser supervisors must work without `fork`, `/proc` or Linux pidfds on the host.
Workspace exec helpers inherit the container's configured numeric user. Do not
override it with a named account that requires another container-engine lookup.
Test model, editor and browser helpers together when changing this boundary.
For JSON subprocess replies, preserve structured provider errors on failure;
report engine startup failures with their exit status and diagnostic instead of
misclassifying them as malformed JSON. Test both alongside a successful reply.
Keep generated browser origins separate per sandbox and validate Host and Origin.
Do not solve VM mount failures with recursive ownership changes or wider host mounts.

Recursive content searches must enforce protected-file rules for every file,
not just the starting folder. Pair direct reads with Bash/native grep, context
lines, hidden/deep files, aliases and public templates. Test protection enabled
and disabled, and native file tools with Bash isolation disabled. A mounted
read-only folder still needs the selected credential-file protection. Preserve
native tool activation and formatting when wrapping execution.

### Trust boundaries for files

- Factory trusts the host and the data folders the user selects. Honor host
  readability, the sandbox's mount modes and the granted roots. Do not require
  the user's UID or private-directory modes on a selected project or data folder.
  Protect Factory-managed credentials at their storage and mount boundaries.
  A file or folder explicitly supplied for Knowledge search defines the scope.
  Do not add filename filters or interpret Git ignore patterns as search rules.
  Keep Factory-managed credentials outside the files, processes and configuration
  exposed to sandbox agents and editor extensions.
- Check what a file rule actually protects. Test a permitted case alongside the
  denied case. For mount and indexing changes, exercise group-writable folders,
  read-only mounts and Windows-backed WSL2 paths when affected. Use the real
  client path so dependency checks and image build steps are exercised.
- When generated client settings depend on multiple saved choices, test changes
  to each choice independently. Confirm that editing one setting gives the same
  effective permissions as a fresh setup with those choices.

## Async work and test isolation

HARD GATE — concurrent test runs must never contend for synthetic sandbox
names. Keep each geometry runner's operation locks private from discovery
through cleanup, including preflight, focused tests and shards. Real child
workers must share their fixture's locks. Give fixtures that use host locks
unique sandbox names per run, including across Python versions and checkouts.
Prove that independent runners can hold the same name concurrently and that
a competing operation inside one fixture still fails. Never weaken production
locks, retry a collision as a substitute for isolation or bypass this preflight.

HARD GATE — validate declared test dependencies in a fresh environment before
publishing changes or starting expensive verification. Install only the project's
`test` extra, then run the existing preflight, including full test discovery.
An ambient development environment or an ad-hoc dependency installation is not
evidence that the declared setup works. Missing imports and empty discovery must
stop preflight before selected tests, test shards or image builds run. Correct
the declared dependencies or fixture contract; do not weaken collection or add
manual package installs to hide the failure. Only the owner's explicit permission
can waive this gate. Reuse the existing preflight jobs; do not add CI jobs.
Before pushing a release candidate, run the complete Python suite locally through
the existing geometry runner on the declared minimum and latest Python, using
the declared test setup. Focused checks do not replace this final suite. Remote
CI confirms that candidate; it must not be the first execution of its Python tests.

- Test runners must own their imports and default discovery independently of the
  caller's working directory or installed checkout. Empty discovery and empty
  selected shards are failures, not successful validation. Exercise each public
  invocation mode from another directory with a shadow package present.
  Compare source ownership through resolved paths, including aliased temporary
  directories; a path spelling difference alone does not imply another checkout.
- For asynchronous test changes, identify the producer, queued consumer and
  observable completion before choosing a wait. Independently delay each queue
  in a regression. Keep real animations and the original behavioral assertions;
  a longer sleep or weaker assertion does not fix ordering. Screenshot fixtures
  use the same completion helpers as geometry tests before positioning a target.
- Required browser controls need a current positive locator rectangle before
  coordinate assertions. A prior visibility check can race a replacement.
  Snapshot optional controls' visibility and geometry together; do not wait for
  a legitimately removed control to return. Keep host-frame occlusion checks.
- When monitoring CI, report failed steps while cleanup and recovery steps
  finish. Read step conclusions rather than waiting for the job's final result.
- An HTTP fixture must read an available early rejection after a broken request
  body pipe without resending it. Preserve response status and diagnostics, and
  keep genuine transport failure visible alongside permitted-request coverage.
- CI verification reuse carries an original successful execution, not a cache
  success flag. Bind its complete source tree, declared images and supported runner contract
  to the same-repository PR, workflow, attempt and successful functional steps.
  Missing proof runs fresh tests. Keep current security and release freshness
  checks live, and preserve required job names and the final aggregate gate.
  Treat receipt archives as data and retain the original run's provenance.
  Hosted runner image labels span cloud kernels and RAM-derived capacity limits.
  Match the declared image, actual runtime versions and enforcement settings;
  exercise rootless identity and mounts on each runner. Keep incidental host
  observations for diagnostics and name the fields that prevent reuse. Do not
  replace actual runtime measurements with a runner label or a package denylist.

- Verify changed test harnesses on the declared minimum and latest stable Python before publishing.
  Mock shared operation boundaries with their real signatures, including keyword-only
  parameters. Create an autospec once from the real owner; change that fixture's
  return value or side effect instead of trying to autospec an already mocked owner.
  Keep a permitted call through the actual entry point. Arrange a
  rendered control's initial value explicitly so the tested action really changes it.
  When changing a form or review contract, update affected fixture request shapes,
  job stage receipts and navigation assumptions together. Keep focused component
  coverage alongside a test through the actual user entry point. A launched job
  or missing stage list does not prove that its changes completed.
  Screen fixtures must load the production application styles. Run changed TUI
  fixtures through the CI geometry runner; plain unittest does not enforce its
  button-layout checks, and Textual's unstyled defaults are not Factory's layout.
  Before positioning controls for geometry checks, finish queued section reveals
  and scheduled scroll animations, including mount-time focus and expansion.
  An already collapsed section need not emit another collapse event.
  Adding an engine-backed phase to a fixture also requires updating its
  orchestration tests: mock that exact boundary and assert the selected image
  reaches it, rather than passing a synthetic digest to a real engine.
  When a model tool's schema changes, check the synthetic model's emitted calls
  against the schema advertised to that client. Host compatibility validation
  can accept an older payload that the current client's tool schema rejects.
  Keep deliberate older-client compatibility cases separate from current calls.
  A read-only helper probe must not inherit stdin intended for a later credential
  write. Use DEVNULL for noninteractive probes, and test the probe-then-write path
  with a real subprocess pipe; replacing sys.stdin with StringIO does not exercise
  the descriptor inherited by a container-engine client using exec -i.
  Resolve child-script and fixture paths from their owning module, and exercise
  the harness through its actual test runner. A direct run from the checkout
  root does not cover a runner that changes the working directory.
  Give permission-sensitive fixtures explicit file modes, and exercise them
  under the application's private umask in a child process. Preserve the
  caller's umask instead of assuming that newly created files are public.
  Compare protocol capability collections by membership unless their order is
  part of the contract. Exercise three or more capabilities and a different
  registration order; two entries can accidentally match sorted storage order.
  Keep live enrollment tokens out of fixture assertion diagnostics.
  Browser command fixtures must verify the focused palette and selected label
  before keyboard acceptance. When stubbing or restoring browser functions,
  use block-bodied `page.evaluate` callbacks that return no function value;
  Playwright can invoke a bare function-valued expression. Check that restoration
  itself creates no navigation or popup before observing the intended action.
  A disappearing menu succeeds only when the
  intended result is independently observed. Force moving options, completed
  navigation, lost focus and wrong selection in regressions; do not force-click
  an unstable option or send Enter to an unrelated control.
  Scope retries to their intended form or global recovery notice. A saved receipt
  can expose global recovery before the original request settles; wait for that
  request's failure before testing the originating form's retry.
  A new chat title confirms selection, not a ready Pi process. Wait for the
  selected runtime's ready status before sending fixture prompts. Force the
  title and empty editor to appear before readiness in a regression. Match the
  shipped editor's empty-document state: CodeMirror's placeholder is real DOM
  text, so an empty document need not have an empty textContent.
  Chat focus can open onboarding before a composer exists. Exercise that
  transition before requiring the composer, and retain restored drafts. Use
  Explorer for a known fixture file when Quick Open itself is not under test.
  Scope filesystem substitutions to the program under test; do not replace
  standard-library factories globally.
- Keep fault injection out of shared interpreter caches. Launch file-size-limit
  subprocesses with `-B`, assert that bytecode writes are disabled before applying
  the limit, and exercise cold imports with a private cache directory.
- Test optional client features when disabled, empty or missing required settings,
  and after removal and restoration. Load the generated configuration with the
  pinned client; JSON assertions alone do not prove that startup works. Never
  enable an unselected provider to make an incomplete configuration valid.
- Keep previous resource ownership until the corresponding client settings are
  written successfully. Test removing optional declarations and failing before
  commit, then retrying, while preserving unrelated user registrations.
  Publish persistent client JSON with atomic replacement so a short write keeps
  the previous complete file. Inject process-wide test limits in a child process.

- If initialization can finish before its initial snapshot is published, adopt
  the current authoritative values before marking it ready. A readiness flag
  alone does not reconcile stale data. Force both callback orders in regression
  tests and assert the state received by the actual client.
- Publish model-visible settings only after the owning change succeeds. Test
  resumed conversations with the pinned clients' actual model requests, not
  just generated hook files. Cached instructions must not contradict current
  settings. Verify the payloads emitted by the installed hook implementation.
- A delivery receipt records what the completed turn saw, not what the host
  currently wants. Test A → B → A changes during completion and cancellation,
  overlapping callbacks, failure/retry and unchanged-turn suppression.
- Keep initial sandbox instructions intact. Later notices identify changed
  settings and point to Factory's current read-only reference; do not repeat
  standing guidance or unrelated settings. Keep full values and relevant examples
  in that reference, and test prompt size, readable access and credential exclusion.

- Give every queued UI event, including Mount and control changes, timer and
  worker result an owner. Resolve widgets on the UI thread. Use `live_ui_owner`
  to check the app, widget and owning screen are running and the screen is still
  on the stack. Use `live_event_control` for a queued event’s source. Shutdown
  starts before children are removed; `is_mounted` can remain true after removal,
  and one attached sibling does not prove the rest of a view exists.
  Give async bookkeeping private names and check the framework's base attributes
  before adding them. Textual's `loading` reactive controls its loading overlay;
  a request token must never be stored there. Exercise the rendered controls,
  including their visibility and geometry, after asynchronous initialization.
  Check request identity on success and failure so an older result cannot
  overwrite a newer one. Invalidate a request when leaving its choice even if
  no replacement request starts. Keep independent load and save state separate.
  When a list has changed, verify the option itself before using a queued
  event’s index.
  Covered live views may accept their own results. Navigation, new actions and
  modal dialogs require `active_ui_owner`; they must not act on a newer screen.
  Hand accepted choices to their caller before another screen can open, and
  give nested confirmation results a caller that survives the menu's dismissal.
- Every async UI failure requires a root-cause and pattern review. Audit the
  other callbacks with the same ownership or ordering pattern, fix confirmed
  cases and add forced-order regressions. Do not close the incident with a
  passing retry or hide it with a blanket widget-query exception handler.
- Test the affected workflow with work still in flight. Cover dismissal,
  replacement or application exit as applicable, plus failure and retry.
  Use a gate or event to force the ordering and assert which screen, data and
  feedback remain after both callbacks finish. Include delivery during partial
  widget removal, with the popped screen’s children still attached, and old
  success/failure after a newer request. Post-prune checks alone are insufficient.
  Preserve completed
  jobs and saved results when their originating view closes; navigation and
  toasts must still belong to the active interaction. Keep a permitted live-owner
  case alongside each discarded-callback test.
- Acknowledge accepted actions in their handler. Update buttons and status when
  the action changes their state. Deliver known worker results to any open
  details view. Polling can read ongoing progress. Tests for these transitions
  should pause the poll and assert the visible state. Use a synchronous
  `start_task(on_complete=...)` callback for current facts and errors; queue owned
  async rendering with `call_later`. Success/failure follow-ups are user actions,
  not completion delivery. Test the real hidden-job path as well.
  Setup actions retained in Jobs must match the latest change to that sandbox
  and connection, including changes from a reopened Settings screen. Test an
  obsolete action alongside a current action that still opens its setup form.
  When a test expects a genuinely asynchronous change, wait for that specific
  result instead of assuming a timer ran during `pilot.pause()`. A refresh
  predicate must belong to the new worker or request; a previous review can
  already satisfy a non-empty-state check. Wait for the exact refresh and
  assert its newly rendered result. Screen-stack insertion precedes
  completed mounting; await the mounted view before a test tears it down. Await
  `pop_screen()` before a second removal; the underlying screen becomes current
  before teardown finishes. Keep forced teardown gates scoped after readiness
  and release them in `finally`. Test
  real Q/Ctrl+Q dispatch separately from forced task cancellation. For real subprocesses, wait for
  a worker milestone and include its status and recent output on timeout.
- Give tests that mock lifecycle work a private lock directory and pass the same
  directory to their subprocesses. Real-engine tests use production lock paths
  and unique sandbox names. Arrange contention explicitly when testing it.
  Exercise affected tests alongside real jobs before calling the workflow finished.
- Keep detached `Popen` children owned until they are reaped. Use
  `host_platform.reap_background` for successful background launches; startup
  failure paths must also retain ownership.
- When adding process supervision, check which process each interruption test
  targets. Test worker death separately from cancellation of its supervisor.
- A child's ready marker does not prove the parent has finished subprocess
  creation. Test cancellation during creation separately from cancellation while
  communicating. Keep ownership of creation until its process can be reaped,
  and finish owned process-group cleanup before deleting staging files.
- Check the saved state and engine names before starting a creation job. Recheck
  under the lifecycle lock before allocating resources. Test stopped containers
  and volumes left after container deletion, including cancellation of either
  confirmation and preservation of similarly named resources.

## Capacity and recovery

- Account for rootless ID-mapped image copies when adding image generations to
  CI. Run released-image upgrades separately from accumulated client fixtures;
  keep both jobs mandatory and record initial/final disk and inode usage.
- Before starting a release PR's full checks after image-input changes, prepare
  and verify matching candidates through the existing image workflow. Validate
  the committed image index against the current recipes first; source-only test
  results do not make the previous release's image index current.
  Keep the promoted report and index together. Verify the report's candidate run
  against the complete emitted index when either changes, before long checks;
  matching recipes alone do not establish matching publication receipts.

- HARD GATE — actionable errors throughout AI Sandbox Factory: never hide a
  failure behind “invalid”, “failed” or “unavailable” alone. Identify the operation
  and rejected value or affected object, explain the exact constraint or underlying
  cause, and retain available exit codes and diagnostic output. Provide a useful
  next step. Redact credentials, not the reason for failure. Test the visible error
  with realistic invalid input and upstream failures; generic replacements block release.

- HARD GATE — preserve diagnostic errors: never replace an upstream or proxy
  failure with an unexplained generic error. Return the actual upstream status
  and error, or the transport error code and message, after removing credentials.
  Record the failure stage, time, request ID and underlying cause in container
  logs. Use the same request ID in the client response. Mark any truncated error
  explicitly. If a stream has already started, log its failure without changing
  the streaming protocol. Test diagnostic visibility and credential redaction
  together, including connection resets and failures during streaming.

- HARD GATE — no elephant-in-a-crystal-shop workflows. Use the smallest change
  that does what the user asked. Preserve workspace files, saved conversations,
  sign-ins, and running work wherever the feature allows it. Replacing a
  container or erasing state requires a concrete technical reason. Prepare and
  validate the replacement before interrupting work. When replacing a running
  sandbox, keep the previous runtime available until the new one works. Test
  what happens when it fails. Preserve whether the sandbox was running or stopped.
  Validate replacement readiness even when the previous container was stopped,
  then restore the stopped state. A running process or stale socket file alone
  does not establish that the replacement can accept connections.
- When keeping data for recovery, provide a named UI entry with its source and
  date, and tested export and restore actions. Job output alone is not a usable
  recovery workflow. State who keeps the data, when and where it is stored, and
  what deletes it.
- Geometry helpers can skip hidden controls. Assert that every control required
  by the tested form was actually checked; an empty set is not layout evidence.
- Check conditional actions inside their parent's visible area. A button with
  the right height can still be hidden by a zero-width or clipped container.
- Before applying an unavoidable restart or loss, name the sandbox, the work
  that will stop, the data that will be removed, and the data that will survive.
  Put those consequences and a clearly named action together. Offer a backup or
  export before confirmation when saved data is at risk. For Pi chat history,
  use **Actions… → Chat history… → Export chat history…**. Test that the confirmed action matches
  the lifecycle path and that unrelated settings changes skip the warning.

- HARD GATE — every validation rule needs a concrete reason. Reject input only
  when it would violate a supported format, dependency or platform constraint,
  security boundary, or a demonstrated resource limit. Name the constraint
  beside the check and test its boundary. Remove unexplained caps on counts,
  lengths and ranges. A convenient round number or a pre-existing assertion
  is insufficient.
- Reconcile declared profile services through reviewed Apply: additions,
  replacements and removals are supported changes. Preserve recovery data and
  test rollback; do not replace missing lifecycle implementation with a blanket refusal.
- Treat an ordinary sustained editor, agent and browser session as the minimum
  workload. Capacity changes must exercise at least ten times the measured
  baseline in the affected layer, with cancellation, cleanup and fault recovery.
  Record the workload and results; a component stress test is not proof of an
  untested end-to-end workload.
- Do not invent fixed process counts, memory quotas, concurrency caps or duration
  cutoffs. Use explicit user settings or a documented protocol/resource need.
  Use backpressure for transient pressure rather than rejecting valid work.
- A transient relay failure must not stop active editor or agent processes.
  Retrying must preserve the same destination and configured network rules.
- Container replacement checks must begin with the actual browser editor open.
  Preserve its address and connection settings on success and rollback; verify
  an authenticated request at the original address. Also cover no open editor,
  a stopped sandbox and service-only operations that leave the workspace alone.
  Exercise ordinary settings updates and rebuilds without profile services as
  well as profile Apply. A profile-only test does not cover the ordinary path.
- Exercise the shipped clients with the editor's inherited environment, including
  Node preload settings. Mocked tool calls alone do not establish usability.
- Native-client fixtures must include the managed hooks used by the configured
  client. Assert that the expected request reached the synthetic service and
  that its result was observed; exit status zero or a startup event alone is
  not evidence that the operation ran.

## Terminal layout and navigation

### Relevance and cognitive load

- HARD GATE — assess cognitive load in every browser view and menu. Show the
  current selection and controls relevant to the user's present decision. Keep
  unused providers, inactive-feature settings, advanced choices and reference
  material behind clearly named Add, Configure or disclosure controls. Compare
  with the terminal workflow; opening a section is not permission to dump all
  unselected alternatives into it. Hiding content must preserve drafts and saved
  choices. Required consequences, blocking errors and the primary next action
  remain discoverable. Record rendered evidence for the applicable states and
  widths in the existing mandatory checklist; do not add CI infrastructure.
- HARD GATE — failed Review and other explicit form actions must reveal their
  error and move keyboard focus to it, even when the same error repeats. An error
  above the viewport with no automatic reveal is forbidden. Preserve the form
  and diagnostic; passive refresh and autosave must not steal editing focus.

- HARD GATE — keep review forms to the current choices and concise summaries.
  Put background explanations and lifecycle reference text behind a nearby
  More information… control. Do not fill ordinary forms with help paragraphs
  or bullet lists. Test that this text is absent until help is opened and that
  dismissing help preserves the form. Keep necessary consequences beside the
  affected choice or its confirmation.

- Start with what the user wants to do and give each common workflow a usable default.
  Show the effect of a choice beside it. Keep provider, model and tuning options in
  clearly labeled advanced settings the user can open during setup or revisit later.
  Apply this principle when reviewing the rest of Factory, including existing screens.

- HARD GATE — clear, consistent labels: use plain, direct names for controls. The same concept must have the same label across screens and engines. Never expose an internal implementation term where an ordinary user-facing name exists. Keep a shared name for each repeated concept and regression-test rendered labels and errors. Review visible copy before release; inconsistent or opaque labels block release.

- Give text a visible hierarchy throughout the TUI. Use section headings, bold
  field labels, plain values, secondary help and distinct command blocks. Use
  the shared `Details` and `Command` widgets for read-only facts and commands;
  never guess a text role from punctuation or style untrusted values as markup.
  Check that the roles remain distinguishable in monochrome.

- HARD GATE — plain, complete instructions: give the reader enough context to
  know what the action affects. Reserve short verb phrases for controls and
  headings. Never write “Create and start downloads about 180 MB.” It omits
  the sandbox and makes a button label sound like the thing that downloads
  the file. Write “The Curlie list (about 180 MB) will be downloaded when you
  create this sandbox.” Use the screen’s context to keep copy short. Write
  “This sandbox uses the list downloaded on 19 Nov 2026” and “A newer list
  downloaded on 20 Nov 2026 is available.” Repeat the product name only when
  it gives the reader information they need. Apply this rule to all UI copy,
  documentation, progress messages and errors.

- Explain unfamiliar terms briefly when they help a choice; for example, connect
  “embedding model” with semantic search. Keep longer explanations in contextual help.

- HARD GATE — changeable configuration: identify summaries of selected behavior as
  current or selected settings and make the existing control for changing them clear.
  Do not describe a selected option as a permanent capability or limitation of Pi.
  Explain a mode by naming it or using “With this mode selected…”. Keep permanent
  security guarantees distinct from configurable defaults. Preserve stable checkbox
  labels and help; their descriptions still explain what checking the box does.

- HARD GATE — stable checkbox copy: the label and help describe what checking
  the box does. Keep both unchanged when the box is toggled. Explain the
  unchecked behavior only when the checked behavior leaves a genuine ambiguity.
  Keep any such explanation visible in both states. Test both states and
  compare the rendered label and help before release.

- Show only information that helps the user make the current decision or take the
  next required action. Derive change notices from the actual diff and selected
  client. Never show unrelated feature exceptions, credentials guidance or advice
  for clients the user is not using.
  Hide an optional copy choice when the source has nothing to copy. Show a
  disabled choice only when a concrete action can make it available.
- HARD GATE — coherent treatment across the UI. Use the same labels, grouping,
  defaults, initial keyboard focus, shortcut hints and feedback for equivalent
  choices. Compare shared settings across coding agents and keep their labels
  and relative order consistent where they serve the same purpose. Group a
  setting differently when the available choices change what the user can do.
  Keep keyboard focus distinct from the primary action as the layout adapts
  to different terminal sizes. Highlight, move or add a separate notice for
  a setting only when it affects the current decision or requires a separate
  action. Apply the same rule to every setting in that situation. If a disabled
  option requires action, explain how to enable it and what happens if the user
  continues without it. Show a setting’s value beside its control, including
  when it is off. Section headings can simply name the settings they open.
  Explain what a copy includes when the user chooses what to copy, and show
  individual values in the review step. A separate “Web Search is off” line
  on the first screen of the copy wizard fails this rule. Show the value beside
  Enable Web Search in Review sandbox.
  When reviewing a change, compare the affected screens and states side by
  side. For every difference in wording, visibility, emphasis or behavior,
  check that it helps the user make a different decision or take a different
  action. Remove differences that serve no purpose.
- Keep short explanations beside their controls. Put longer explanations behind
  a labeled help control near the setting. Use natural, connected language in
  the help.
- Do not add help text to a self-explanatory control unless it explains a
  consequence the user needs to know. “Allow file uploads” needs no sentence
  underneath about copying files into a writable folder in Explorer. Put upload
  instructions in the relevant help or documentation.
- Preserve existing details when moving or condensing settings help or
  documentation. Removing a detail requires explicit user authorization.
- Render independent actions, effects and changed settings as separate bullets.
  Never compress a list into a paragraph or a semicolon-separated sentence.
  Use a short sentence only for one coherent fact.
- Keep completion feedback to the result and necessary next steps. Put background
  explanations in help or documentation; do not repeat all possible caveats on
  every successful operation. Show restart/reload requirements before Apply and
  actionable reconnect steps after success, never after failure.
- Include a notice only when its condition is true: for example, Slack credential
  guidance requires a Slack credential change; Git identity guidance requires an
  identity change. Choose the reconnect instruction for the selected client.
- QA must test both presence and absence of conditional notices, inspect narrow
  screens for readable bullets and visible actions, and remove irrelevant or
  repeated text before release.
  After focus and layout settle, check that validation errors are actually visible,
  including short errors in scrolling forms and monochrome terminals.

- Group each label, control and explanation in one `.setting`. Put the help
  below its control and leave one blank row between groups. In compact forms,
  leave one clear row above and below a borderless input or dropdown so its
  value is distinct from the label and help. Count the visible rows once:
  the space below the last field also separates it from the next group.
  Use the shared `.spaced-form-fields` style. Test for both missing and
  doubled gaps using rendered positions. Check the whole ordinary form,
  from its heading through its buttons, at 80×24, 120×40 and 220×50.
  Long forms and errors can scroll inside the dialog while actions stay visible.
- Single-line text inputs and closed dropdowns use one terminal row at every
  terminal size, including when focused. Opening a dropdown shows its option list.
  Leave one blank row between its label and the field. Keep adjacent Browse,
  Generate or other field buttons on the same row and at the same height.
  Check that the text stays visible on focus and after validation errors.
  Align checkboxes with the other controls in their group. Indent controls
  within an explicitly nested section. Use the shared checkbox from `tui_widgets.py`.
  Test alignment against the visible label or adjacent field. An existing
  offset or screenshot is not a layout requirement. When the design changes,
  correct conflicting assertions and review the rendered result before updating screenshots.
- Keep related choices in a consistent order and use the same label pattern.
  Advisors are Codex (OpenAI), Claude (Anthropic), Antigravity (Google).
- Give table headers and data rows one line each. Leave exactly one blank line
  below the header and between adjacent rows. Use the same dark background for
  every data row and a visibly different background for the gaps. A gap must
  ignore clicks. Check a populated table with the first, middle and last rows
  visible, then scroll and check the fixed header again.
- Open text-entry dialogs with the cursor in the first editable field. If the
  user must choose a provider or a saved key first, focus that selector. Test by
  opening the dialog and typing immediately, including while search results load.
- After a user chooses Upgrade, Apply or Recreate, highlight that action and
  focus it in the confirmation. For deletion, disconnection or cancelling an
  update in progress, focus the choice that preserves the current state. Keep
  Cancel visually secondary. Test Enter immediately after opening and Escape.
- Give inputs persistent labels. Use placeholders for examples and keep titles
  and fields aligned at the left edge. Size setup forms to their contents and
  give them a maximum width. Let the form shrink in a narrow terminal, and
  keep its actions aligned to the form edges. Size short fields for the
  values they hold. Give paths and longer text room where it helps. Use extra
  width where it improves readability, such as a table with many columns.
  Stack dependent choices in order, with Profile below Coding agent. Check
  that widening the terminal leaves compact controls and actions together.
- Align page Back/Cancel left and the primary action right, at the form edges.
  Group dialog actions on the right, Cancel before Save. Keep contextual actions
  beside their object. Every button uses one terminal row at every screen size. Keep vertical padding
  outside the button. A taller button requires explicit user consent and a
  named exception in the build check. There are no approved exceptions.
  Dock page actions below scrollable
  fields, with three columns of side padding and a blank row above and below
  their contents. Reserve the status-bar row separately; it must not cover the
  bottom padding. Put after-save choices, such as opening the editor, beside the final
  action rather than between unrelated sections. Keep buttons visibly distinct
  from their section background; constrain dialogs and scroll their fields so errors cannot hide Save.
  Escape cancels dialogs without applying changes.
- Put common tasks in the visible Settings menu. A shortcut should open and focus
  the existing form, not duplicate its save logic. Keep optional setup collapsed
  and show its state in the heading. Open Model Providers on initial sandbox review.
  Separate adjacent review sections with one blank row. Disable fields whose controlling option is off.
- Review rendered screens at 80×24, 120×40 and 220×50, including expanded sections, long
  paths, errors and keyboard focus. Check monochrome checkbox states too. Geometry
  tests complement visual inspection; neither replaces the other.

For TUI changes, capture and visually inspect the affected screens and states
at the sizes above. Check alignment, padding, label/control/help grouping,
scrolling and visible actions. Fix layout problems before committing and record
the findings. Passing automated tests alone does not complete visual review.
Run affected rendered tests through `tests/check_button_heights.py`. Fixtures
representing shipped screens must load the application's styles.
Prefer shared layout rules over per-screen spacing overrides. Contextual buttons need
two columns of inner padding and separation from surrounding prose; modal actions use
the same responsive height as page actions. Indentation must express a parent/child
relationship, never compensate for unrelated alignment errors. In Textual CSS, use
complete margin values when overriding one side; a more specific side override can
clear the other margins. Verify the rendered gap, not just the stylesheet.
Application CSS can override a screen's `DEFAULT_CSS` regardless of selector
specificity. Put overrides at the appropriate stylesheet precedence and check
rendered control text as well as widget bounds after a label changes.

### Browser controls

Editor reconnection follows the ready editor's process identity, independently
from job feedback or navigation. Keep the last valid identity across temporary
unavailability. Test same-address replacement and rollback, completion between
polls and unrelated job rotation; preserve host drafts and avoid extra reloads.
Host completion can precede the paired browser's next poll. Before testing an
edit after replacement, wait for the changed editor document; the outgoing
workbench can still be visible. Force that ordering and retain frame/navigation
diagnostics alongside the real file-save assertion.
Never expose the editor's private control token to the browser.

HARD GATE — browser toolbars and notches overlay the editor. Never reserve
blank space, margins or padding for them. Collapsing, expanding or hovering
must not move or shrink the editor iframe. Test full-viewport editor bounds
and absence of outer-page overflow at desktop and narrow sizes.

Use the shared brand tokens and field renderer. Keep browser controls and shared
operations available when adding a TUI setting. A browser
coverage exception must name a real host-only operation; a descriptive string is
not an implemented flow. Test compound features through their rendered forms,
real workers and resulting sandbox state, including credential failure and retry.
Keep browser-entered keys out of descriptors, reviews, job files and logs; pass
them to workers over stdin and check their absence from public responses.
Keep icons, navigation, labels,
control spacing and review actions consistent across sections. Use searchable
checkboxes for multiple selections. Inspect every changed screen over the real
editor and at narrow sizes, including drafts, help, review, progress and errors.
Check asynchronous results and preserved drafts as well as layout; see the
browser toolbar fixtures in `TESTING.md`.
Field IDs must not collide with the toolbar's fixed IDs. Exercise each new field
in Chromium and assert that its edit enables Review and produces no page errors.

## Changes and docs

Keep CLI and TUI parity for new or changed Factory operations. Share behavior
and validation in non-UI code and document the CLI path; UI-only navigation needs
no command. Test domain behavior through shared tests, then check each affected
interface; retain the real lifecycle and recovery gates rather than duplicating
the whole suite per interface.

- HARD GATE — fresh sandboxes: release checks must exercise first launch with
  existing project settings in both Pi CLI and FrostPi, without manually seeding
  trust in the test. Project resources must load, ordinary workspace operations
  must work, and project configuration must not override managed permission rules.
  A failing fresh-sandbox check blocks release.

- HARD GATE — lifecycle jobs: test the real creation worker with a provider
  selected. The fixture must exercise startup, provider setup, a diagnostic
  failure, rollback, and retry with the same name. For lock changes, test both
  the Factory child that must reuse the lock and an independent command that
  must be refused. Route subprocesses that call Factory from a job through
  the lock handoff, including commands whose output is captured. Mocked calls
  and a successful build do not establish that creation or an update works.
  The fresh-sandbox CI job runs this check before any release.

Identify repositories as `owner/repository`, with a link when available. Name fork
parents and upstream repositories separately. Never use an unqualified repository name.

Keep a checklist of outstanding implementation, verification and Git work for
each affected repository. Recheck it before reporting completion. Commit the
required source, tests, assets and dependency pins on the authorized branch.
Verify them from the commit in a fresh checkout. Check for untracked files in
each repository, and record any test that still needs a result. For sign-in
features, test an authenticated action with the promised credential isolation.
A sign-in screen alone verifies only that the client opened.

### Definition of finished

A request to make a change includes committing and pushing the verified change
to the intended remote branch. Do this without waiting for a separate request.
Follow any instruction to hold the push or show the change for review first.
Keep unrelated changes in the checkout out of the commit.

Before calling the job finished, check the requested behavior, commit the
changes, push them and confirm the commit is on the remote branch. Verify any
release or upstream pull request included in the request. Tell the user what
shipped, where it landed and what checks passed.

Check `git status` before taking on the next job. Finish, commit and push the
current job's changes before switching tasks. If the user asks you to pause or
review the work, or if a decision, test or push is blocked, report the exact
uncommitted files, what is still pending and why. Keep the paused work accounted
for so it can be picked up without being forgotten.

Production changes must land on `main` after testing, both here and in every
dependency repository changed for Factory. Temporary branches are allowed, but
publishing Factory with production work left only on a dependency branch is
forbidden. Pinned Git dependencies must be reachable from their repository's
`main` branch; the release checks enforce this gate.
Before committing a dependency pin, verify the exact SHA is published and is an
ancestor of remote `main`. Public PRs for separate commits do not establish that
the combined pinned source is published. Test the exact pinned source.

During pre-release development, use the current configuration format and defaults.
Do not add migrations or legacy fallbacks for disposable local test sandboxes.

Do not maintain custom vendor security patches or dependency overrides.
Use upstream releases and the documented scan policy.
Agent/editor findings are informational; credential-companion and gateway findings
retain blocking gates. Functional tests and Factory protection tests remain blocking
for every image. Record reviewed false positives in the scoped ignore list.

Run the relevant suites in `TESTING.md`. Extension implementation and unit tests
belong in the extension repository; this project pins and integrates them.
Image integration fixtures must work with both local tags and published digests.
Pass the tested image explicitly between steps; do not assume a preceding check
left a locally built tag in the engine. Candidate browser checks use the editor
bundled in that image.
For bundled library updates, run the existing functional probe in mandatory
image verification. A client version or unrelated CLI check does not exercise
the updated library.
When moving an upstream image, update its Dockerfile and automated pin resolver
together. CI registry authentication must reach base-image pulls and metadata
resolution, not just pushes. Test authenticated builds and anonymous access to
published images separately.
Transfer public registry references between CI jobs through artifacts when they
can contain a configured login name; secret filtering can suppress job outputs.
Test the producer-to-consumer handoff, not just each helper in isolation.
Dependency canaries must use the production installer and the complete managed
input tree. Derive expected file contents and modes from the original production
tree, not the staged fixture; test that a newly added managed input arrives
without a fixture allowlist change. Verify installed inputs before starting
clients. Stop dependent steps on the first setup failure. Inspect the actual
tool reply before attributing a fixture failure to production behavior.
Fault injection must target the current publisher and assert that it fired.
Share transaction faults between the fast transaction test and real-engine fixture
so a writer refactor cannot silently disable recovery coverage in one of them.
Inspect completed step conclusions even while a CI job is running: a workflow
can continue after a failed step. A later step starting does not prove earlier
checks passed.
Async, thread-pool, browser and proxy checks require local socket IPC. A restricted
shell can allow creating a socket pair but block writes, leaving Python waiting
at thread-pool shutdown. Use execution permissions that allow local sockets;
verify a minimal control before diagnosing a codebase hang. Never count an
interrupted check as passed or add a product workaround for a shell restriction.
Update pins in `ai_sandbox_factory/containers/dev/extensions.lock.json` or the
security directory’s `sources.json`.
FrostPi uses the standalone Pi already installed in the container. Factory pins
FrostPi source in the extension lock and builds its VSIX from that commit.
Conversation recall defaults to Lite in both clients; keep its mode tied to the
saved sandbox options. Its dependency lock lives in `containers/dev/compaction-recall/`.

Write short, direct documentation explaining supported behavior and actual setup.
**Hard gate for user-facing copy:** assume readers know what a local model is.
Remove reminders about where local chat models process data from docs, starter
guides and UI help. Document the actual controls and setup steps.

Each sentence should explain an action, mechanism, contract or actionable limitation.
User setup guides describe normal installations on supported hosts. Keep test
infrastructure and validation history in `TESTING.md`, not in user prerequisites.
Keep prerequisites specific and examples runnable. Remove repeated explanations,
generic cautions and statements that merely restate a control’s label. Link to
an existing explanation instead of duplicating it.
Keep private names, credentials, conversation history and investigation logs out of
this public project. Add an example or test when it explains a contract better
than another paragraph.

Dependency maintenance must cover manifests inside pinned source archives and
literal recipe installers as well as local locks. Derive duplicate version
checks from their owning declaration; do not create a second stale pin in an
installer assertion. A check must resolve its inputs before reporting current.
Incomplete discovery or an unknown declaration blocks promotion. Installer-major
updates must exercise the installed native functionality, not just module imports
or executable presence. Keep required install-script approvals in each owning
manifest and test the selected binary version or a real native operation in the
final image. Keep ordinary
dependency updates separate from weekly OS-cache invalidation, and recheck
upstream versions before the first stable publication. An existing tag retry
must finish that tag's retained evidence instead of minting a new release.
Compare a path-scoped Git dependency using the builder’s archived and unpacked files, including executable modes and Git export attributes. Preserve its tested provenance pin when those files are identical; an unrelated repository commit is not a package update. Pair unchanged-source coverage with real content, mode, export-attribute and archive-failure regressions.

HARD GATE — merge only with the required tests and exact promotion evidence
for that PR head. Follow the [release gates](TESTING.md#release-gates) in order.
Keep the actual command, interpreter, checkout, source/index identity and
completed result for each applicable gate. Failed or unfinished checks still
block; agent judgment cannot substitute for evidence. Stable publication has
its own preflight and final checks. Routine upstream version drift is not a
reason to hold a green, tested PR or switch its dependency pins.

For a main push that would cut a stable release, check the candidate's dependency
freshness and record its exact source and image index before running the long
tests. Resolve freshness again just before the first stable tag; a preflight
receipt is not permission to publish, and an existing-tag retry must only
resume the checked release. PR and candidate workflows still run their tests
without the stable release gate. The receipt distinguishes advisory version
drift from required checks. Resolve maintenance advisories in their own
tested updates. A security finding, source or image mismatch, missing
evidence, or uncertain resolver result is not routine version drift.

Keep the release guard, candidate-promotion guard and main-push triggers aligned for all source, test, action, policy and evidence inputs. A superseded run must have a replacement run. Resume only matching checked inputs; reconcile a lost publication reply against the exact remote commit and tag before retrying. Classify a remote object as absent only from an explicit not-found response, never a transport or permission error.

Keep cadence monitoring separately retryable from dependency resolution and builds. Require every planned image scan before reporting coverage. Suppress a pending update only when its unmerged, verified source and non-image dependencies match as well as its images. Run affected lint checks before longer fixture tests; after a fix, test both the rejected case and the valid unchanged/retry path before publication.

Run lock compiler code without host publication credentials, checkout access or
proxy-environment forwarding. Preserve the trusted input manifest and accept
only validated regular lockfile outputs; reject symlinks and source-changing
directives. Test credential exclusion and malicious compiler outputs through
the real container boundary.

Release versions use UTC CalVer. On pushes to `main`, GitHub starts the release
workflow for package changes and for changes to its source, tests, actions,
workflows, scan policy and image evidence. A checks-only push releases only when
package changes remain unpublished. Pull requests and manual runs also run the
checks. Publish the latest commit on `main` only when its checked inputs match
the tested commit.
Keep update checks off the UI thread. Upgrades require confirmation and must
preserve running sandboxes.
