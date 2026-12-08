# Native web application implementation plan

Status: implementation in progress; the local checkpoint is described below.
The existing sandbox browser toolbar remains a separate, supported interface.

## Outcome and boundaries

Factory gains a native web management application alongside its CLI and TUI.
Normal interactive startup starts or attaches to a local server by default.
The browser provides management forms and navigation, rather than a streamed
terminal. All three interfaces use the same operation owners, permission rules
and outcomes. FrostPi and the sandbox editor remain independent applications.

The work includes the existing management capabilities: sandbox lifecycle and
creation/copy; settings and agent requests; models and credentials; connectors;
folders; libraries and profiles; chats and prompts; service data; defaults; and
container/application updates. It does not add model providers, remote access,
multi-user hosting or an Electron application. Electron may later use the same
frontend and API with a narrow native adapter.

## Architecture and ownership

Keep domain behavior in `operations.py`, `creation.py`, `updating.py`, the
`settings_*` modules, `registry.py`, provider modules and container-update owners.
Add explicit application requests/results where those owners need a common
entry point. Do not publish a separate SDK or migrate every CLI/TUI action first.
Refactor one workflow at a time, keeping existing invocation and cancellation
contracts covered. Never expose a route that accepts arbitrary CLI arguments,
Python method names or shell commands.

| Boundary | Implementation responsibility |
| --- | --- |
| Application use cases | Validate sandbox identifiers, resolve configured state root, project safe public responses and call existing domain owners. Root, instance and operation identity are server-owned. |
| Controller and HTTP adapter | Single root-scoped loopback server; private control endpoint; authentication, API/build compatibility, static assets and lifecycle. Starlette/Uvicorn with one worker; blocking short calls run off the event loop. |
| Operation receipts | Shared private invocation/result storage and small operation-specific adapters to existing supervisors. No second execution engine. |
| Draft storage | Private, revisioned host records with server-side permitted-field projection and explicit recovery/discard. |
| Frontend | React/TypeScript/Vite; API client, application navigation, grouped forms, review, drafts and job views. Business validation and change compilation remain in Python. |
| Platform integration | Host path conversion, browser opening and verified terminal handoffs belong to `host_platform.py` and existing CLI owners. |

Use a few focused modules for these boundaries, not an extensible framework.
Stage 1 adds Starlette/Uvicorn runtime requirements compatible with supported
Python versions and the existing dependency freshness policy. Avoid multipart
dependencies unless the upload implementation actually requires them; raw streamed
archive uploads do not require a multipart form parser. New Python subpackages
must be included in setuptools' explicit package list.
Keep frontend sources, lockfile and build configuration under the package's
owned source tree so release freshness includes them. Ship the production bundle
and asset manifest in Git, wheels and sdists. CI rebuilds from the lockfile and
rejects drift. Coordinate `package-data`, `exclude-package-data` and `MANIFEST.in`:
wheels contain the frontend's built bundle/manifest, while sdists also retain the
frontend source/lock/build inputs needed for maintenance. Both retain all other
existing runtime assets. Exclude frontend `node_modules`, caches and unsuitable
source maps from both distributions. A clean Git checkout/archive must install and run with Python
alone; end users must not need Node, a Vite server or a frontend compilation step.
Validate nested assets explicitly. Keep the frontend in the existing npm/Python
freshness scan rather than inventing a separate update policy. When automated
maintenance changes its manifest, lock or build tools, regenerate and verify the
committed production bundle before preparing the candidate commit. Use the same
locked build command/tool versions as CI. A stale-bundle rejection alone is not
enough: ordinary dependency maintenance must produce an installable candidate.

### Server lifecycle and authority

- Interactive executable startup starts or attaches to one detached controller
  per resolved Factory state root. Put this hook at the real launch boundary;
  constructing a Textual app in a unit test must not start a host server.
- `web` starts/attaches and opens a freshly paired browser; support printing the
  pairing link. `web stop` stops the listener without cancelling accepted jobs.
  Closing a tab or the TUI leaves the server running. One-shot CLI commands do
  not start it. Provide an explicit disable option and an owned foreground mode.
- Default to `127.0.0.1` with an automatically selected port and display the actual
  address. An explicitly selected busy port produces an actionable error; do
  not silently substitute another port. Server-start failure leaves the TUI usable.
- Use a private root-derived control record, singleton lock and authenticated
  protocol/build handshake. Never trust a PID or an occupied port alone. Recover
  stale metadata only while owning the singleton; an unresponsive lock holder
  is a conflict to diagnose, not a process to replace blindly.
- Pair with a short-lived, one-use fragment code exchanged for revocable session authority.
  Remove the fragment after exchange. Validate exact Host and browser Origin,
  including on pairing, and require authorization for private reads and writes.
  Keep bearer values out of query strings, logs and persistent browser storage.
  A missing Origin is not accepted for browser mutation routes.
- Serve only packaged application assets, with restrictive CSP/framing rules,
  no wildcard CORS and no runtime CDN requirement. Management authority is never
  granted to sandbox editor/viewer origins. Render reasons/logs as text.
- Return explicit public projections, not `Service.inventory()`'s raw config.
  Saved credentials expose status only; typed credentials use write-only routes
  into their existing host/companion owners. Exclude them from logs and drafts.
- Keep one owned `Service` and single-flight inventory refresh. Preserve offline,
  invalid-configuration and externally busy states. Close its feed on shutdown.

### Shared operation and recovery contract

The frontend creates a stable invocation ID before submitting a reviewed action.
Under existing ownership locks, the server validates the complete request and
durably admits it before dispatch. Repeating that ID with the same action returns
the existing status/result; a changed payload is rejected. A new invocation cannot
execute an already consumed review. A crash between admission and dispatch is a
recoverable interrupted/uncertain state, never an automatic replay.

Review binds the current session, root, actual sandbox generation, normalized
operation and relevant saved revisions. A sandbox name alone is insufficient.
Persist generation identity atomically under lifecycle ownership, including safe
adoption of existing sandboxes; retain it across replacement and change it after
deletion/recreation. Owner-specific revisions protect library, editor, defaults
and other changes outside the current settings revision's coverage.

Manager metadata belongs in a reserved private `.manager` namespace under the
state root, outside individual sandbox directories. Its name cannot match
`SANDBOX_NAME`; do not put a `config.json` directly beneath it. Verify sandbox
inventory, copy/export and cleanup scans exclude it. Keep the
invocation, progress and canonical terminal receipt there. Reuse existing batch
receipts/stages; the detached worker/supervisor finalizes a self-contained result
there before releasing its lifecycle/worker ownership, independently of HTTP
polling. Keep `settings_batch.read_result(state, id)` compatible for the current
toolbar. Immediate CLI deletion must not erase the manager's result before a
browser polls. Keep completed,
failed, cancelled, interrupted and uncertain outcomes distinct. Preserve completed
and remaining steps, including setup follow-ups, and provide actionable errors.

Private execution completion and published agent-request delivery are separate.
Preserve the existing request finalizer: deliver terminal request status after
releasing lifecycle/job ownership. A private completed execution receipt cannot
prove the agent received the result or justify clearing its attention indicator.
Show delivery pending/failure accurately; do not add a second poll-driven finalizer
or make delivery depend on an open manager. Existing request recovery remains
owned by `settings_requests`, including racing finalizers and receiver changes.

Detach the whole trusted supervisor: creation's parent owns reservation cleanup;
update supervisors own their Apply gate. Do not detach only the child or put long
operations in request-scoped threads/ASGI background tasks. Keep a locked operation
and inherited-descriptor handoff in the same synchronous execution context; never
carry a thread-local lock across an async thread switch. Accepted jobs survive
HTTP disconnect and controller restart. Cancellation is a separate explicit
operation that respects the supervisor's current cancellation boundary.

The foreground CLI retains its current signal and closed-output behavior. A CLI
pipe failure may request cancellation before Apply; after the gate it waits for
a consistent outcome. Browser disconnect must not impersonate that cancellation.
Adopt shared receipts as each workflow is integrated; do not claim that historical
in-process TUI jobs become recoverable retroactively. Display external CLI/TUI
activity honestly when only its lock/state is known.

### Drafts and configuration review

Save each non-credential edit to private host storage, keyed by root, sandbox
generation or creation-draft identity, and independent draft ID/revision. Tabs
use independent drafts; recovery/takeover is explicit. Reject stale writes and
ignore out-of-order acknowledgements. Show Saving, Saved or the actual save error.
Only an acknowledged save is durable; protect pending edits during navigation.
After abrupt browser/process failure, recover the last acknowledged revision.

Authorize saved fields on the server, including nested/provider/plugin fields;
frontend password controls alone cannot identify credentials. Protect prompt
content as private data. Never silently expire drafts. Provide Saved drafts with
Resume and Discard. Secret entry stays in memory or existing private staging;
if reload requires reentry, retain the rest of the draft and explain that clearly.

Reuse `settings_catalog`, `settings_controls`, `settings_draft` semantics and
`settings_batch.prepare_forms` against one saved baseline. Compile section deltas,
including removals, so unchanged snapshots cannot overwrite other changes.
Global Review changes shows all changed groups, current/proposed values, actual
runtime effects and any replacement. Back preserves edits. One Apply executes
the reviewed combination once; partial completion reconciles only confirmed steps.
Share affected field/group/draft behavior with the existing browser toolbar through
small reusable modules and behavioral fixtures, without forcing a toolbar rewrite.

Agent requests use `settings_requests.Requests.review/approve/reject` and existing
delivery authority. The bell opens the exact request; all requested changes appear
together. Agent requests do not consume or overwrite a manual draft.

## Interface and capability coverage

Use Factory's existing `browser_assets/brand.css`: charcoal surfaces, gold active
states/primary actions, native sans-serif UI and supporting monospace labels.
Use readable prose, flat sections, restrained radii and visible semantic spacing.
Keep help beside its own control. Preserve subcategories, group selection,
select-all/clear-all and filtering; do not flatten the settings hierarchy.

Main navigation is Sandboxes, Library, Jobs and application settings/defaults,
with a visible requests bell. Use a searchable sandbox table and a detail view
for overview, grouped settings, containers and activity. Creation/copy uses the
existing validated draft and a review before resource allocation. Destructive
confirmation names the content affected. Orphan cleanup is its own specifically
reviewed action, not an implicit consequence of approving creation.

Before implementing each row, enumerate its actual actions from the CLI parser,
TUI action maps and domain owner. Maintain a coverage record identifying native
web behavior, any terminal requirement, integration test and completion status.
The existing `test_cli_parity.py` is a starting inventory, not proof of behavior.

| Capability group | Existing owners / required behavior |
| --- | --- |
| Inventory, diagnostics, Open | `operations`, `sandbox`, editor/viewer owners; include stopped/offline/failed creation and real ready-client result. |
| Grouped settings and requests | `settings_*`, `request_access`; one complete review and the actual final worker/request outcome. |
| New, copy, lifecycle and deletion | `creation`, `cli_lifecycle`, `operations`; resource conflicts, cancellation, follow-ups, workspace/home preservation and explicit deletion choices. |
| Models, credentials and voice settings | Provider/hosted/local-model owners; discovery, selection, saved-key status, endpoint-bound credentials and existing voice configuration. No new provider integration. |
| Connectors, repositories, SSH and advisors | Existing grant/credential owners; preserve grouping, permission enforcement and verifiable host sign-in/unlock. |
| Folders, resources and editor settings | Existing validation/platform owners; real host path selection, mount modes, starting directory and independent editor origins. |
| Library, profiles, skills, prompts and defaults | Registry/projection/profile owners; preserve hierarchy, immutable inputs and workstation-wide ownership/revisions. |
| Settings/chats/service-data transfer | Existing archive/session/data owners; preserve source ownership, reviewed digest and private staging through failure/retry. |
| Container and application updates | Existing update owners; selective replacement, rollback and installation-wide update coordination. |

Host directory selection uses authenticated directory metadata and explicit path
entry with existing WSL conversion. Browser uploads are not retained bind mounts.
Archive uploads stream to owned private staging; no arbitrary file-content API.

TTY-only actions use an exact tracked handoff resumed by a command in a real
host terminal. A private one-use handoff names the allowed operation/target;
report actual exit/cancellation and verify the operation's postcondition where
available. Pending handoffs remain visible until completion or explicit cancel.
A copy button or terminal exit alone cannot prove successful authentication.
Native terminal launchers are optional small platform adapters, not a prerequisite
or a generic browser shell. The management application itself remains native web.

## Implementation sequence and acceptance

Each stage is a reviewable change with its own targeted checks. These stage names
do not require one oversized PR each; split at the named ownership boundary when
necessary. Keep unfinished functionality explicitly preview-only. Enable default
interactive autostart only after the final acceptance gate; final behavior remains
default-on. Do not call the application a TUI replacement before parity is complete.

| Stage | Concrete deliverable | Acceptance before the next dependent stage |
| --- | --- | --- |
| 1. Packaged shell and read path | Frontend build/manifest; controller/auth/static assets; safe inventory; navigation and branded sandbox list. CLI `web` start/open/status/stop. | Python-only Git/archive, wheel and sdist installation; packaged browser loads; auth and singleton cases; offline/error states; original CLI/TUI still work. |
| 2. Shared recovery and first mutation | Private draft/invocation records; exact worker finalization; grouped manual settings and agent-request bell/review/apply through existing workers. | Actual settings state and request delivery confirmed; duplicate/lost replies do not repeat work; CLI cancellation unchanged; drafts and results recover after restart/deletion. |
| 3. Lifecycle and creation | New/copy/start/stop/open/delete for a documented basic supported setup; full creation/update supervisor ownership; durable pending setup follow-ups and conflict review. | Real-engine basic lifecycle with saved data and explicit cleanup; cancellation before/after gates; worker/controller death; naming/ownership races. Cross-agent/provider/SSH/advisor/import combinations complete with their Stage 4 owners. |
| 4. Remaining management parity | Complete the specialized coverage rows, including creation combinations, host paths, terminal handoffs, imports/exports and independent provider settings. Installation-wide application self-update is explicitly Stage 5. | Every included action has a working native flow or accurate tracked terminal continuation; actual postconditions and permission boundaries tested and linked in the coverage record. |
| 5. Updates and default launch | Installation-wide update admission/drain; stale clients and server restart; interactive startup integration, recovery controls and user documentation. | Concurrent supported CLI/TUI/controllers cannot be overlooked during self-update; active workers/drafts/results preserved; default launch and failure fallback tested through actual executable. |

Self-update must coordinate the shared installation, not only one root's job list.
Use an installation-scoped gate honored by affected supported supervisors and
controllers, or defer replacement visibly until their work verifiably finishes.
External uncoordinated package-manager updates require stale-build detection;
the controller cannot guarantee control over them. Finalize the update outcome
before restarting the server; require fresh pairing without losing drafts/results.
This later gate does not require routing all CLI work through HTTP.

## Testing plan

The following are required test scenarios, not claims of passing tests. Prefer
existing harnesses and disposable synthetic data. Proposed new test module names
are chosen when the corresponding implementation exists; do not document a
nonexistent command as an available check.

| Test boundary | Required positive and forced-failure coverage | Evidence |
| --- | --- | --- |
| Installation and build | Clean Git/archive install and wheel built from sdist, outside checkout with Node absent; every manifest asset resolves; altered source/stale bundle rejected; changed-lock maintenance regenerates the bundle; nested assets and packages present, development caches absent. | Installed executable and real browser, no development server or editable-import substitute; isolated maintenance preparation fixture. |
| Controller lifecycle | Two simultaneous starts for one root; distinct roots; occupied explicit port; stale record with free lock; held lock plus failed handshake; restart/new port; stop with accepted job. | Real child processes, singleton/ownership assertions and useful visible diagnostics. |
| HTTP authority | Permitted paired request alongside unauthenticated private inventory/draft/receipt reads, paired cross-origin reads, wrong/missing Host/Origin, expired/replayed pair, revoked/stale session, traversal/malformed identifier, cross-root/instance attempts and hostile text. | Real HTTP plus browser pairing for reads and writes; secrets absent from projections, errors and logs. |
| Shared use cases | One permitted call through each real public entry point; CLI/TUI/browser produce the same normalized change and result where their contracts match. | Existing owner tests plus actual application adapters, not mocks of the adapter being tested. |
| Admission and retry | Disconnect after durable admission but before response; duplicate identical invocation; same ID/different payload; new invocation/consumed review; controller death before fork and after dispatch. | One actual mutation or explicit uncertainty, original receipt retrieved, no automatic repeat. |
| Ownership and finalization | CLI changes reviewed revision; same-name delete/recreate; immediate CLI deletion after finalization before polling; restart and lookup after later jobs; `.manager` excluded from inventory/export/cleanup. | Root-owned exact stage/result survives; stale review refused without touching newer sandbox or manager records. |
| Cancellation | CLI closed pipe/signals before and after Apply; browser disconnect; explicit browser cancel at each supported supervisor boundary; process creation and communication interrupted independently. | Existing CLI behavior retained, detached web work independent of transport, owned children reaped and cleanup complete. |
| Draft durability | Every edit, delayed/reversed saves, disk-write failure, navigation/reload/new port, independent tabs, stale takeover, endpoint switch and explicit discard. | Last acknowledged draft restored; pending/error visible; non-secret work retained; credentials never persisted. |
| Combined settings | Multiple categories, removals, unchanged overlapping snapshots, connector membership, grouped filtering/selection, imports plus settings, stale review, partial failure and retry. | Rendered global review plus real worker Apply and saved/runtime state; no single-section fallback or false success. |
| Agent requests | Bell opens correct current request; permitted multi-change approval, reject, cancellation/stale receiver/review, manual draft present and worker failure; gate receiver reply after private completion while another finalizer races, then review the next request on first attempt. | Actual post-release delivery outcome observed separately from execution; attention and manual draft preserved; current finalizer ownership retained, no extra permissions. |
| Files, transfers and terminal handoff | Permitted host directory/WSL path; read-only/group-writable selection; rejected invalid path; import tampering/failure/retry; handoff never claimed, cancelled and genuinely completed. | Actual selected mount or verified imported data; source preserved; real helper invocation and postcondition, not a clicked Done button. |
| Layout and accessibility | Keyboard/focus, visible errors/saving/progress, grouped hierarchy, semantic gaps, narrow and desktop viewports, reduced motion and host-frame occlusion. | Real rendered production styles; current positive control geometry before coordinates; existing TUI at 80x24 when affected. |
| Updates and coexistence | Active CLI/TUI and another root during self-update; stale cached page; worker-owned receipt before restart; failed update/rollback; unrelated sandbox stays usable. | Actual supervisor/install gate ownership, retained drafts/results and actionable stale-build state. |

For asynchronous tests, identify the producer, queued consumer and observable
completion. Use events/gates to force order, and wait for the exact new result.
Do not replace completion with sleeps, weaken an assertion to match a bug, or
call a launched job/changed title a completed operation. Pair every rejected or
discarded callback case with permitted live behavior. Keep model responses
synthetic; this work needs no paid inference or personal credentials.

### Test execution and CI cost

1. During implementation, run the affected Python modules through the existing
   geometry runner and relevant frontend type/lint/unit checks. Run changed
   harnesses on the declared minimum and latest stable Python. Test actual TUI
   launch separately from isolated Textual fixtures.
2. Add a small host-only browser suite for the installed server, authority,
   drafts and fake-engine transport failures. Use Chromium for the full new UI
   suite and targeted pairing/layout/smoke checks in the existing supported Firefox
   path. No new browser/platform support campaign is implied.
3. Begin with one real manager-to-worker settings flow in the existing
   fresh-sandbox fixture, using its prepared images, browser prerequisites and
   installed wheel. As later stages add materially different boundaries, extend
   that shared run with lifecycle supervision, actual agent delivery, representative
   synthetic credential assignment/service action and transfer/handoff outcomes.
   Every action needs a browser/HTTP-to-real-owner contract test; each distinct
   integration boundary also needs its actual resulting state/authority checked.
   Link these results to the coverage row before declaring it complete. Reuse
   focused owner regressions rather than creating a complete container for every
   transport or form assertion. Do not claim one happy path proves later parity.
4. Integrate frontend locked build/drift/type/lint checks into the existing
   packaging/preflight flow. Update release source/change detection if any build
   input sits outside its current enumeration. Check direct Git installation,
   source archives and sdist-built wheels. Cover maintenance bundle regeneration
   without changing image recipes. Run `actionlint` when workflows change.
5. Keep existing mandatory checks and exact-input PR/main verification reuse.
   Ensure new functional steps are included in the existing receipt validation;
   no renamed step or new job may bypass release aggregation. Do not rebuild
   container images for host-only UI files or weaken image freshness checks.
6. Record compact test results by suite and outcome for each implementation
   change. Preserve failing step diagnostics, finish cleanup, and remove only
   fixture-owned containers, volumes, profiles, servers and staging.

When Stage 5 enables default startup, existing interactive subprocess/PTY fixtures
must explicitly disable the web server unless it is under test, or own and stop
their controller in cleanup. Retain a positive real executable TUI launch and
a failing-bind case; do not weaken the product default to keep tests quiet.

## Local prototype checkpoint

The first prototype implements a paired loopback controller, inventory projection,
shared settings categories, private host drafts with revision checks and recovery,
the shared combined-settings preview, and admitted background settings Apply
with canonical job outcomes. Model requests support grouped review, approval,
rejection and separate execution/delivery status through the existing request owner.
It includes packaged browser assets;
Node is needed only when rebuilding the frontend. See [prototype usage](web-manager.md).

Reviewed Start, Stop, browser Open and Delete use detached existing operation owners with
root-owned results. New/Copy, model catalogues and selection, hosted connections,
private provider keys, shared provider settings, custom-adapter setup and Library
profile/provider operations now have native workflows. Terminal-client handoffs,
remaining dedicated setup and transfer forms, other Library areas, installation
updates and default TUI startup remain unfinished. The visible controls identify
these limits. No complete runtime parity or general-release claim follows
from this checkpoint. Additional mutating workflows must pass their own durable-job and interruption
gates before activation. Frontend maintenance/build-drift integration
and the full installation/platform/release matrix also remain release gates.

## Completion and release gate

The feature is ready for general release when the capability record is complete;
installed Git/wheel/sdist/browser checks pass; required shared owner and real-engine
tests pass; data-preservation/authority/race gates pass; and supported launch and
platform handoffs have recorded results. Perform a focused user acceptance pass:
open web from normal Factory startup, create/copy and open a sandbox, review
several settings together, approve an agent request, recover an interrupted draft
and job result, then stop the web app without stopping the sandbox.

Update user documentation with startup/shutdown, recovery, terminal requirements
and the private draft/credential distinction. Keep development and release checks
in `TESTING.md`. Review complete staged sources and generated assets for private
material before committing/publishing. Planning approval is not a passing runtime
test or a claim that this implementation has already shipped.
