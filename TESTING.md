# Development and tests

Start with the local suites below. For a focused check, go to
[native agents](#native-agent-regression-checks), [Pi and FrostPi](#frostpi-editor-and-shared-pi-goals),
[the file picker](#file-and-folder-picker), [connectors](#service-connectors),
or [platform checks](#platform-checks).

From the checkout, install the package into a virtual environment:

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/python tests/check_button_heights.py --preflight
.venv/bin/python tests/check_button_heights.py
npm ci --prefix ai_sandbox_factory/containers/inference --ignore-scripts
node --test tests/test_knowledge_policy.mjs tests/test_provider_runtime.mjs tests/test_web_search_policy.mjs tests/test_inference_broker.mjs tests/test_editor_watch_fallback.cjs tests/test_sandbox_context.mjs tests/test_reviewed_actions.mjs
```

Before publishing or running expensive checks, verify the declared test setup
in a fresh environment. An existing development environment can hide an
undeclared dependency. Install the `test` extra rather than adding missing
packages individually:

```sh
factory_preflight_dir=$(mktemp -d)
python3 -m venv "$factory_preflight_dir/venv"
"$factory_preflight_dir/venv/bin/python" -m pip install -e '.[test]'
"$factory_preflight_dir/venv/bin/python" tests/check_button_heights.py --preflight
```

Preflight imports the complete unit-test collection before running its focused
checks. Missing imports or empty discovery fail immediately. The existing release
and image-planning jobs run this same gate in fresh environments before their
dependent test shards or image builds. Keep the environment until its checks
finish, then remove only that disposable directory. Run the gate on the declared
minimum and latest supported Python when changing test setup or the runner.
Before pushing a release candidate, run the complete suite locally with
`tests/check_button_heights.py` on both versions, using `--shard` if needed.
Focused checks do not replace this final local run.

## Choosing checks during development

After preflight, pass the affected test modules to the geometry runner, for
example `python tests/check_button_heights.py test_web_access test_tui`.
Combine overlapping selections in one invocation. Use the full command above
once the candidate inputs are ready, including any dependency updates.
The geometry runner already runs unittest discovery.

| Change | Focused checks |
| --- | --- |
| Website categories | `test_web_access`, affected terminal forms, installed browser selection and a restricted sandbox download |
| Pi permission dependency | Permission and cancellation tests in Pi packages, affected image builds and the clients using those images |
| Image publication records | Image source, maintenance, promotion and release tests against the emitted index |
| Container job scheduling | `test_verification_reuse`, workflow lint and the moved commands with their target runner prerequisites |

The eight CI groups partition one suite per Python version. If a group fails,
rerun that group on unchanged inputs with `--shard GROUP 8`. Retain the other
successful groups and check that all eight finished on the same source.

## Scratch VM on Linux

Run the focused `test_scratch`, `test_scratch_ui`, `test_manager_scratch` and
`test_settings_requests_contract` modules through the geometry runner. Then
use a private wheel installation with the [scratch extra and KVM](docs/scratch-vm.md).
Run the two live fixtures sequentially on a disk with room for two guest disks
and the host reserve. Use the existing Playwright environment for the second.

```sh
python tests/scratch_linux_live.py --cli /absolute/path/to/ai-sandbox-factory
python tests/browser_manager_scratch_live.py --cli /absolute/path/to/ai-sandbox-factory --output /tmp/factory-scratch-report
```

The CLI fixture checks SSH, allowlisted package and registry traffic, Compose,
offline mode, transfer, disk growth, retained state and reset. The browser
fixture exercises the installed manager, its actual editor, lifecycle workers
and workspace retention. Each creates a private directory under `/var/tmp`
and retains it for inspection on failure.

## GPU changes

GPU permission and request checks run without GPU hardware:

```sh
.venv/bin/python tests/check_button_heights.py test_gpu_access test_settings_requests_contract test_request_access test_settings_requests
```

Hardware validation must also use an owned disposable sandbox with GPU access
enabled through Factory. Test the same application through the installed agent's
protected Bash tool, with CPU/software fallback disabled. `tests/gpu_egl_probe.py`
checks a Mesa hardware renderer and a rendered pixel; `tests/gpu_blender_probe.py`
checks a selected Cycles backend and an actual image. Run Blender with
`--factory-startup` and pass a new disposable output filename. Device visibility
alone is not a rendering pass. See [GPU setup](docs/gpu.md) for host and application
requirements. Preserve an off-by-default check, reviewed enable/disable, retained
workspace/private-home data, unavailable-device rejection and failed-replacement
recovery alongside successful hardware use.

## OpenCode

Run `python tests/browser_opencode.py --output /tmp/factory-opencode` with
Playwright Chromium, tmux and the installed Factory command on PATH. Set
`FACTORY_TEST_PRIVATE_INSTALL` to the wheel environment’s site-packages directory.
The test creates a sandbox with a synthetic local model and verifies that two
parallel tool calls with a shared ID prefix return distinct, correctly paired
results. It clicks through the live viewer, checks that OpenCode sees the
change, approves a shell command and a Factory request in the browser, then
verifies a CLI conversation after Stop.

### Retiring the Mistral tool ID workaround

[OpenCode #58323](https://github.com/anomalyco/opencode/issues/58323) tracks
the truncation of parallel call IDs. When applying an OpenCode upgrade, the
updater checks the tagged Chat Completions adapter. If that conversion changes,
test the candidate in a disposable checkout with the plugin registration and
Dockerfile copy removed. Run the installed-wheel OpenCode test above. If the
stock client keeps both results paired and continues the conversation, remove
the plugin, update check and workaround-specific maintenance assertions together.
Keep the parallel-call regression. If the collision remains, update the check
against the candidate’s actual conversion before promoting it.

## Release gates

Use this order to catch setup and input failures before long builds. Keep receipts
and investigation logs outside the checkout. A failed or unfinished applicable
check blocks the next publication step; only the owner can grant an exception.

1. Read every failed leaf step from the previous candidate, including steps that
   finish during cleanup. Record the failing entry point and actual contract.
   Aggregate failures and repeated notifications are not additional root causes.
   Review the actual producer and receiving code before starting the final long
   suites. Each runner needs its own images, tools and artifacts; aggregate
   coverage does not prove that the runner executing a check has its inputs.
2. Install only `.[test]` in fresh environments for the minimum and latest
   supported Python. Run `tests/check_button_heights.py --preflight` with each.
   Confirm the checkout, interpreter and environment used by the full suite;
   foreign-directory and shadow-package settings belong only to their dedicated
   ownership tests. Do not carry their `PYTHONPATH` into general suites.
   Check browser prerequisites in the actual browser-fixture interpreter too;
   the unit-test extra does not include Playwright. Reuse prepared browser
   environments instead of silently adding packages to the unit environment.
3. When preparing a dependency update, resolve it before expensive verification
   with `scripts/update_image_dependencies.py --require-current --output PATH`.
   Resolve every update or error in that maintenance task. Ordinary fixes may
   keep the verified pin; they do not need a fresh dependency update first.
   Ordinary dependency updates do not request `--refresh-os`; weekly and
   security maintenance select that option explicitly.
   Daily scheduled checks still resolve all components and scan the images.
   When every change is a verified release advisory, the report lists the
   updates for Monday. An urgent image finding, a non-routine change or a
   manual update can start maintenance sooner. An incomplete check fails.
4. Exercise the basic browser and fresh-worker workflows required by `AGENTS.md`,
   plus the affected real client and failure/retry paths. Run the complete local
   Python suite through `tests/check_button_heights.py` on both runtimes before
   committing or pushing the candidate. Retain completed results for the exact
   source; builds, imports, selected tests and remote CI do not replace them.
5. Run `python tests/browser_manager_startup.py /path/to/installed/ai-sandbox-factory`
   with Playwright Chromium and Firefox. Use the installed wheel outside the checkout.
   Both the desktop and terminal links must pair in fresh browser contexts,
   survive reload and open New sandbox. A replay must fail and a fresh manual
   link must work. This is required even when longer sandbox checks are reused.
   Review the complete public diff and build/install the package from the clean
   commit. When image recipes changed, use the existing image-candidate workflow
   and its complete emitted index. Reuse only verified unchanged recipes; do not
   invalidate unrelated caches or assemble a partial index by hand.
   Pi common image smoke checks interrupt a synthetic Python build-dependency
   download inside a network-disabled container. The shipped installer must
   recover and produce the complete package before publication can proceed.
6. Commit the verified promotion pair using its actual producer and validation
   contract, then complete the existing required checks on that exact head.
   Require artifact, committed index and promotion evidence to agree. Preserve
   original run/attempt provenance; a cache hit or launched job is not a pass.
7. Merge after the required PR checks and promotion evidence pass for the exact
   head. Routine availability of a newer dependency does not block this merge.
   Stable release preflight is separate; to preview its receipt on a committed
   candidate, run `python scripts/prepare_factory_release.py --check-only
   --freshness-report PATH` (write the receipt outside the checkout).
8. Verify the main run, final publication check, actual stable tag, installed
   package and retained image evidence. If publication partially succeeded,
   recover that exact run and tag rather than minting a replacement release.

Source changes invalidate their affected evidence. Retain unchanged valid proof
and rerun the affected boundaries; never omit an unfinished check or weaken an
assertion to advance. Current upstream versions can change during verification;
keep the independent final freshness gate enabled. Receipt entries under
`advisory_components` report ordinary validated version drift: leave the tested
pin and source/image evidence untouched and run the separate dependency updates.
A pi-packages update can wait for maintenance if it only advances the Pi SDK
or only updates indirect npm dependencies to newer patch versions. For the
latter, verify the registry archive URL and integrity hash at both versions.
The package list, other metadata and all files outside the lock must match.
Check the pinned archive, native sources, ancestry and successful compatibility
runs for both revisions before treating the change as routine. Unknown or failed checks, source or
digest mismatches, non-routine lock changes and blocking security findings
still prevent publication; preparing a newer build never substitutes for the
candidate's own verification.

These suites use fixtures without account credentials. For macOS, put fixtures
under your home directory so Podman Machine can share them:

```sh
export TMPDIR="$HOME/Projects/pi-sandbox-test-tmp"
mkdir -p "$TMPDIR"
.venv/bin/python tests/check_button_heights.py
```

Workstation defaults and reusable Web Search keys share one save owner:

```sh
.venv/bin/python tests/check_button_heights.py test_creation_defaults test_defaults_alias_ownership test_web_access test_cli_contracts test_cli_management test_manager_creation test_tui.WebAccessUITests
```

Run these checks on minimum and latest supported Python. They force process
death before and after commit, interrupted recovery, a concurrent reader and
distinct configuration aliases sharing keys. They also verify stale-form
rejection, private recovery files, preserved external edits and drafts, and
delivery after a terminal form is covered or dismissed.

The local web manager uses its existing shared owners for settings and lifecycle.

Workstation defaults use private disposable host configuration:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_defaults test_creation_defaults
.venv/bin/python tests/browser_manager_defaults.py --output /tmp/factory-web-defaults
```

Run the changed harness on minimum and latest supported Python. It exercises
stale-baseline recovery, explicit draft copying, current controls after Resume,
key reentry, local-save failure and lost Apply replies through the actual root
worker. Public drafts, browser storage and Jobs must exclude entered keys.

Maintenance checks use prepared local image inputs:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_maintenance
.venv/bin/python tests/browser_manager_maintenance.py --image IMAGE --editor-archive ARCHIVE --output /tmp/factory-web-maintenance
```

The browser applies a selective container update, checks the saved terminal
client and explicit browser launch, stops only the editor, and applies Rebuild.
It verifies actual container identities, retained workspace and private-home
files, stopped-state preservation, and recovery of the same job after a lost
reply. The fixture removes only its own disposable resources.

Transfer checks use a cached Pi workspace image and a disposable stopped container:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_transfers test_chat_history test_settings_transfer
.venv/bin/python tests/browser_manager_transfers.py --image IMAGE --output /tmp/factory-web-transfers
```

The browser exports settings, imports a Pi conversation and exports the restored
chat. It checks the files and job receipts, saved draft recovery, host filename
aliases, late replies and responsive form geometry.

Settings archive creation uses the native ZIP verifier and creation workflow:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_creation_import test_settings_archive test_settings_transfer
.venv/bin/python tests/browser_manager_creation_import.py --output /tmp/factory-web-creation-import
```

Run the changed harness on minimum and latest supported Python. The browser
exports a disposable Podman sandbox, loses the inspection reply, moves the
source ZIP, and creates an independent recipient from the retained verified
copy. It checks recipient folders, package identity, retained project files,
completed native steps and form geometry at desktop, tablet and narrow widths.
The owner checks also cover stale inputs, explicit token-save effects and
receipt failure after atomic replacement, process death before the final
inspection receipt, and retained partial or unrecorded copies.


Creation conflict cleanup delegates resource deletion to the native creation
owner and limits pre-resource cleanup to the exact reserved partial state:

```sh
.venv/bin/python tests/check_button_heights.py test_creation test_manager_creation_cleanup
.venv/bin/python tests/browser_manager_cleanup_layout.py --output /tmp/factory-web-cleanup-layout
.venv/bin/python tests/browser_manager_creation_cleanup.py --image CACHED_IMAGE --output /tmp/factory-web-cleanup
```

Run changed harnesses on minimum and latest supported Python. The layout fixture
uses explicit synthetic scope without applying it and checks long collections,
search, paging, details, keyboard focus, consent and responsive modal geometry.
The native fixture removes only its disposable reviewed resources, retains an
unrelated container and volume, keeps the mounted form’s private credentials,
and retries the identical submission after a lost reply. It also recovers partial
state cleanup after a browser reload while preserving unknown state, host files
and container resources. The native checks cover changed reservations, directory
identities and checkpoints, credential-independent public compilation, stale
resource reviews and exact HTTP receipt recovery.


Private service setup uses synthetic credentials and local status checks:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_service_keys test_repository_store test_repository_access
.venv/bin/python tests/browser_manager_service_keys.py --output /tmp/factory-web-service-keys
```

The browser enters setup through Settings, keeps its peer settings draft on
return, checks private-input retention and stale responses, and recovers the
original job after a lost reply and reload. It verifies Slack token changes,
project-bound repository tokens, SSH public keys and advisor setup using its own
disposable companions. It checks credential exclusion from drafts and Jobs and
removes its synthetic resources. Run the changed harness on both supported
Python endpoints.

Editable profile checks use a disposable Podman sandbox and the built browser manager.

```sh
.venv/bin/python tests/check_button_heights.py test_manager_profiles test_settings_batch
.venv/bin/python tests/browser_manager_profiles.py --output /tmp/factory-web-profiles
```

The browser forks a profile alongside a memory change, resumes its saved draft,
reviews unchanged and modified files, and rebuilds from a fresh review after a
stale one. It checks the applied profile, workspace and private home. The owner
tests force a build failure and verify the editable source survives a retry.

Shared browser layout and one-click Open regressions use disposable local state:

```sh
.venv/bin/python tests/browser_manager_layout.py --output /tmp/factory-web-layout
.venv/bin/python tests/browser_manager_open.py --output /tmp/factory-web-open
.venv/bin/python tests/browser_manager_jobs.py --output /tmp/factory-web-jobs
.venv/bin/python tests/browser_manager_collections.py --output /tmp/factory-web-collections
```

Run changed harnesses on minimum and latest supported Python. Layout checks use
the built assets at desktop, tablet and narrow widths: bounded keyboard menus,
compact fields, table and footer containment, retained accordion edits and a real
provider Add action through native draft and serialized review. Open checks use
actual HTTP admission and editor-link validation with simulated prepared-editor
effects. They force lost replies, replacement documents, cached-page restoration,
reload and manager closure; accepted jobs and exact retry receipts remain recoverable.
The layout fixture also exercises manual keyboard tabs, attached content panels,
distinct accordion header/body surfaces, nested Advanced options and retained
edits after keyboard collapse and expansion,
shared terminal/browser category order for all coding agents and retained drafts
when switching agents,
61-item skill pagination, metadata search, full details and focus restoration
after refresh/removal, visible item errors and the native application update
notice. Update detection is synthetic; it makes no external release request.
The container-backed lifecycle check below remains required for actual editor and
FrostPi readiness. Neither local fixture calls a model or external service.

Jobs checks cover compact rows, every native status, search, pagination, explicit
details, retained results and owned cancellation. Collection checks cover native
AWS metadata and isolated container observations, record menus, draft recovery,
full metadata, failed-refresh preservation and responsive status visibility.
Open checks also verify the separate loading tab, reduced-motion progress and
document ownership.

Creation checks:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_creation test_copy_settings test_creation test_prompt_controls test_runtime_context test_manager_jobs test_settings_workspace_ui
npm run lint --prefix ai_sandbox_factory/web_ui
npm run test --prefix ai_sandbox_factory/web_ui
npm run build --prefix ai_sandbox_factory/web_ui
.venv/bin/python tests/browser_manager_creation.py --output /tmp/factory-web-creation-check
.venv/bin/python tests/browser_manager_creation_recovery.py --output /tmp/factory-web-creation-recovery
.venv/bin/python tests/browser_manager_creation_setup.py --output /tmp/factory-web-creation-setup
```

The browser check creates two uniquely named disposable Pi sandboxes using current
Factory images, exercises New and Copy through the built application and removes
its own resources. It checks saved drafts across navigation, grouped review,
copied profile and prompt selection, narrow layout, worker completion and separate private
homes. It applies prompt instructions with another settings area, clears a stopped
sandbox’s copy without replacing or starting it, and preserves Library and peer
copies. Installed Pi sends synthetic requests to a container-loopback fixture;
the check inspects the exact primary prompt separately from session-title requests.
No external inference or account credentials are used. Owner regressions force
stale prompt reviews, partial completion, publication and restoration failures,
and uncertain receipts without replay. The process regressions separately force
cancellation, supervisor death, cleanup failure and late terminal publication.

The setup fixture reviews hosted credentials, resumes a local model selection,
creates a workspace with a password-protected editor and verifies that Copy
gets independent private settings. Its Jobs checks hold a browser Open past
user activation, preserve a replacement tab, and reject changed sandbox
instances during model and SSH setup. Use `--followups-only` to exercise the
Jobs actions against a synthetic completed receipt without creating a sandbox.

The recovery fixture changes workstation defaults after opening and reviewing a
New form, preserves stale and legacy drafts through explicit cloning, and forces
a storage failure before submission. After a lost reply and cold reload, the
same review and invocation recover one actual creation. Both interpreter runs
check the retained project and remove their own sandbox.

Web Search key controls use the native credential stages in the combined review:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_search_credentials test_browser_features test_settings_batch test_settings_requests test_manager_jobs
.venv/bin/python tests/browser_manager_search_keys.py --output /tmp/factory-web-search-keys
```

Run both on minimum and latest supported Python. The browser fixture owns one
disposable sandbox and checks combined settings/key Apply, key-only replacement
and removal without container replacement, exact retry after a lost reply,
distinct-endpoint draft recovery, private-input retention, and narrow layout.
It verifies that public drafts, reviews and jobs contain no entered keys and
removes its containers and private state. It sends no search or inference request.

Advisor permission controls use the native companion schema:

```sh
.venv/bin/python tests/check_button_heights.py test_advisor_controls test_advisors test_browser_shell test_settings_workspace_ui test_settings_batch
.venv/bin/python tests/browser_manager_advisors.py --output /tmp/factory-web-advisors
```

Owner checks serialize the combined candidate into the existing validator and
provider configuration producer, verify its category, preserve default-provider
order and test removing the default, clearing limits, disabled preferences and
stale forms. Styled terminal checks run at 80×24. The browser check creates and
deletes its own Pi sandbox, applies advisor and resource edits together, checks
the actual companion configuration, then disables the grant. It checks narrow
layout and retained model preferences without copying sign-ins or invoking a model.

Native connector-row checks cover recoverable public drafts and existing grants:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_rows test_manager test_builtin_connector_controls test_connector_controls test_settings_batch
.venv/bin/python tests/browser_manager_connector_rows.py --output /tmp/factory-web-connector-rows
```

The browser check creates and deletes its own Pi sandbox. It exercises inferred
and explicit hosting-service choices, advanced options, numeric SSH ports across
incremental typing and autosave, private-URL rejection/recovery, AWS grant review,
narrow layout, and a real SSH/Git/repository worker Apply. Installed Git reads the
applied author through its normal configuration lookup. Synthetic trusted host
keys are generated locally; no account credentials, SSH server connection or
external inference are used. Existing repository and SSH companion suites remain
the authenticated transport checks.

Editor, environment and file-selection checks use the same settings compiler:

```sh
.venv/bin/python tests/check_button_heights.py test_editor_controls test_editor_settings test_browser_shell test_manager_creation test_manager_folders test_settings_workspace_ui test_settings_batch
.venv/bin/python tests/browser_manager_editor.py --output /tmp/factory-web-editor-check
```

The editor browser check uses disposable saved state and real detached workers,
without starting containers or calling external services. It verifies private
password handoff, Argon2 persistence, exact retry after a lost Apply reply, retained
input during navigation and delayed review, explicit discard, metadata-only file
selection, and desktop/narrow layouts. Owner checks force stale reviews, forged
private handoffs, rollback and persistence errors, and paired-toolbar refusals
alongside permitted changes. The New/Copy browser check also verifies environment
and Pi seed initialization in actual containers, fresh copied homes without those
paths, and combined environment, prompt, approval and editor Apply. Run changed
harnesses on the minimum and latest supported Python versions.

Model catalogue and selection checks use synthetic metadata, without inference
requests or account credentials:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_models test_cli_local_models test_operation_locks
.venv/bin/python tests/browser_manager_simple.py --output /tmp/factory-web-guided-check
.venv/bin/python tests/browser_manager_models.py --output /tmp/factory-web-models-check
.venv/bin/python tests/model_selection_runtime.py --image PREPARED_PI_IMAGE
```

For the installed-package check, use the release wheel and an empty target.
Keep the browser test dependencies in the test environment.

```sh
target=$(mktemp -d)
(umask 077 && .venv/bin/python -m pip install --no-deps --target "$target" "$wheel")
FACTORY_TEST_PRIVATE_INSTALL="$target" .venv/bin/python tests/browser_manager_models.py --output "$target/results"
```

The Simple browser check covers keyboard navigation, draft edits, all four
website list combinations, restoring restrictions, hosted choices, the saved
setup shortcut and responsive layouts through Review. The models check creates
a uniquely named sandbox through Simple setup, filters
duplicate IDs across two local servers and verifies that only the chosen port
was granted and the second model selected before Open. Use `--expert` for the
full form or `--unrestricted` for Expert with unrestricted networking.
Both flows load the editor workbench, resume a saved model draft, apply two
defaults, refresh the catalogue and select the current chat model for approvals.
The test forces old and new catalogue responses independently, checks the narrow
layout and stopped sandbox diagnostic, and removes its containers and private data. The runtime
check uses a prepared Pi image with networking disabled. On a Linux host it
checks the actual engine process's lifecycle descriptor through worker death,
output after pipe closure, completion and container descriptor exclusion. It also
checks installed Pi's default selection, stale reviews, Azure deployments,
Bedrock profiles and preservation of unreadable settings and project overrides.
It also tests the shipped model helper against a loopback HTTP fixture inside
the network-isolated container: the short test prompt, output limit, successful
reply, provider rejection diagnostic and unchanged model/authentication files.
Its report counts synthetic HTTP requests separately from external inference.

The explicit model test and speech-discovery forms have a built-browser check:

```sh
.venv/bin/python tests/browser_manager_model_test.py --output /tmp/factory-web-model-actions
```

It uses synthetic model owners with the real authenticated API, saved drafts,
reviews and job admission. It forces a lost Apply reply and verifies one test
operation across retry. Speech discovery independently delays an old response,
returns an upstream error and completes after the voice controls are removed.
The current model input and saved draft remain intact. No provider account or
external inference request is used.

Hosted connection forms and credential handoff have separate synthetic checks:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_connections test_manager test_manager_lifecycle test_manager_models test_hosted_models test_cli_contracts
```

Local/plugin and workstation-key controls use the same private worker handoff:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_provider_keys test_manager_connections test_manager test_saved_provider_keys test_cli_models test_cli_local_models test_provider_credentials
.venv/bin/python tests/browser_manager_provider_keys.py --output /tmp/factory-web-provider-keys
.venv/bin/python tests/browser_manager_provider_keys_runtime.py --output /tmp/factory-web-provider-keys-runtime
```

Shared provider-plugin configuration has additional owner and rendered checks:

```sh
.venv/bin/python tests/check_button_heights.py test_provider_controls test_settings_batch test_settings_workspace_ui
```

These checks combine several plugin edits, removals, local ports and network
changes in either order, preserve policy comments, and reject changed package
bytes or executable modes. A damaged cached snapshot is preserved while a fresh
review can publish a verified alternative. Credential-bearing endpoints are
excluded from public descriptors, drafts and reviews, including saved legacy
values on unrestricted sandboxes. Terminal checks force refresh completion
during navigation and after a newer edit, and keep a permitted fresh refresh.
The runtime browser check installs a synthetic plugin, applies its settings with
other areas, explicitly refreshes the installed adapter, and disables it while
preserving its saved home data. It also checks the plugin form at 390 pixels.
Adapter setup runs through Models, reviewed admission and the native container
worker. A lost submission reply must return the same job, and the actual adapter's
written settings are checked before disabling it. `test_manager_models` also
covers custom-adapter catalogue/action refusals, managed-provider separation and
offline, authentication-required, error and malformed results without replay.

Owner tests exercise native assignment, save-only, replacement, disconnect and
Forget with synthetic companion and credential-store boundaries. They enforce
hosted/managed review separation, exact endpoint scopes, preserved newer
assignments, private metadata projection and uncertain results without replay.
The browser check retains a typed password and draft through Forget, refreshes
both saved-key lists and forces a lost assignment reply. The runtime check creates
one disposable sandbox through New without local ports, then applies ports and
memory together through Settings. It checks one completed configuration stage,
the local provider and required gateway rule, and retained unrelated rules. It
assigns its key through the actual companion,
discovers an authenticated local HTTP fixture and uses installed Pi through the
gateway. It disconnects the key, checks unchanged container identities and workspace
contents, disables discovery through Settings, and removes its resources. Local
and voice groups retain their independent expansion while editing. These checks
use no external inference.

The runtime check also selects its workspace through the host-folder picker and
applies a picked relative starting directory with the other settings. Directory
selection has separate metadata and built-browser coverage:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_folders test_manager test_settings_controls
.venv/bin/python tests/browser_manager_folders.py --output /tmp/factory-web-folders
```

These checks cover paired browser authority, directory-only output, workspace
containment, private-state refusal, hidden folders and pagination, missing paths,
permission errors, broken links and symlink loops. Forced replacement before and
after opening the directory verifies enumeration stays on its checked descriptor.
The browser preserves drafts through cancellation, errors and typed-path changes;
old successes and failures are checked after body consumption and rendering.
An initial response is released between selecting the path and pasting text;
the editable value and exact submitted path must remain the user's input.
It also checks pagination reset, blocked outside links and narrow modal geometry.

Additional host-folder grants use the shared row descriptors and native mount
validation in New, Copy, browser Settings and terminal Settings:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_folder_grants test_manager_creation test_settings_controls test_settings_batch test_folders test_settings_workspace_ui test_cli_lifecycle
```

These checks preserve incomplete rows, explicit removal during Copy, canonical
reviewed paths and read-only/write choices. They reject replaced reviewed paths
at admission and native preparation, preserve literal spaces in paths, and check
the internal creation flag through the real CLI parser. The terminal test reviews
actual folder grants at 80×24 after mounting and layout complete.
`browser_manager_folders.py` checks row focus and identity through edits and removal,
exact durable creation saves, failed review and readable mount summaries.
`browser_manager_provider_keys_runtime.py` creates a read-only mount, verifies a
real write is refused, changes it to write access with the other settings, and
removes it while preserving host files and the sandbox home.

The model and credential checks reject secret-bearing endpoint drafts, bind password input to its
review without persisting it, preserve newer companion assignments and distinguish
known refusal from an uncertain admission. They force a competing caller before
admission, config-only removal with a credential still present, constructor failure
and post-write failure. The frontend API tests retain that distinction across
HTTP refusals and lost transport.

Library package management uses native registry workers with synthetic local
folders and a local Git repository:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_library test_registry test_manager_lifecycle test_manager
.venv/bin/python tests/browser_manager_library.py --output /tmp/factory-web-library
```

These checks install, update and unregister profiles and providers while keeping
host sources, applied snapshots and saved drafts. They force registration changes,
local source replacement, a lost Apply reply, worker death and obsolete metadata
responses. Reviewed plain-folder copies reject file, directory and root symlink
replacement after validation. Package tests bind mutations to the reviewed Library
directory, retain old snapshots through permission and directory-layout changes,
and check durable publication before registration. They force short writes,
post-replacement sync failures and interrupted initialization retries, including
an existing Library beneath a searchable but unreadable ancestor. The browser
exercises failed review and known admission refusal, exact retry, explicit removal confirmation and the fixed action
footer at 390 pixels. No remote Git source, container or model request is used.
Prompt add-ons also exercise private multiline draft recovery, literal text in
the complete before/after review, exact-name removal and preservation of assigned
sandbox copies. Native tests force an alias change between review and write for
create, edit and remove, and directory-sync failure after replacement. The latter
keeps readable instructions and an uncertain job without replay. Duplicate names
are rejected before review and when a competing save occurs during execution.

Credential process cases gate the actual private stdin handoff and native
credential subprocess boundary. They verify natural worker exit, retention of
both host locks after supervisor death, truncated-input rejection and recovery
without redispatch. The host engine receives descriptors; the container does not.

The built forms also have a synthetic browser check without a provider key or
container creation:

```sh
.venv/bin/python tests/browser_manager_connections.py --render-only --output /tmp/factory-web-connection-forms
```

It checks Bedrock’s saved-key capabilities, retained passwords across authentication
changes and the credential fields sent through the actual review API. Inventory
is a fixture; the form, draft and review handlers are the application’s own.

An opt-in browser check uses a supplied Hugging Face test token for credential
verification and metadata, without inference or a remembered workstation key:

```sh
.venv/bin/python tests/browser_manager_connections.py --test-key-file /private/test-key.env --output /tmp/factory-web-connection-check
```

It creates one disposable sandbox through New, preserves password entry during
cancelled navigation, explicitly leaves without passwords, resumes the nonsecret
draft, recovers from known and uncertain submissions, and saves and removes the
actual provider connection. It checks editor and manager credential exclusion,
the narrow review and the resulting companion state, then removes its own data.

Run `tests/check_button_heights.py --preflight` before pushing. It checks Python
syntax without executing files or writing bytecode, then runs the shared settings
navigation, CLI parity and settings coverage checks. It also includes new,
non-ignored Python files. CI runs this gate on the declared minimum Python before
starting the complete minimum/latest suites and container jobs. The same gate
checks that Git dependencies are on their main branches and promoted images match
their build inputs. These checks supplement the full suites and final release
freshness check.

Commit `.github/image-maintenance.json` together with its promoted
`ai_sandbox_factory/images.lock.json`. Preflight verifies a changed pair against
the selected run's complete candidate-index artifact before the integration jobs.
Run `python scripts/factory_image_evidence.py --base BASE_REVISION` locally for
the same check. Unchanged pairs retain their release evidence without requiring
expired Actions artifacts; in-progress reusable candidate runs validate their
index after its upload.

The geometry runner resolves imports and default discovery from its own checkout.
It supports no arguments for the full suite, explicit unittest names, and
`--shard INDEX COUNT`; an empty run or shard fails. Explicit unittest discovery
arguments retain their selected directory. Its ownership regression runs these
entry points from another directory with a conflicting package on `PYTHONPATH`.

For section geometry, use `tui_geometry.settle_scroll(pilot, section, scroller)`
before positioning or checking controls. It waits for the section's queued reveal,
the scroller's queued movement, and scheduled animations. The regression delays
each queue independently. Screenshot fixtures use `settle_capture` before final
positioning. Wait for an exact model selection, rendered summary or debounce
callback when that result matters; a fixed sleep is not completion evidence.

`tests/browser_geometry.py --output OUTPUT` forces a missing rectangle followed
by a relocated control in a real cross-origin iframe, with synchronous and
asynchronous Playwright. It also rejects permanent hiding and host occlusion.
Required coordinate checks use its current locator rectangle; optional host
controls use one visibility-and-geometry snapshot. The CI navigation step runs
this regression before container fixtures.

Workflow changes also require `actionlint .github/workflows/*.yml`. CI uses the
official actionlint image at an explicit release version; the existing daily
`ci-tools` dependency refresh updates it alongside the scanner. Corrected PR
commits cancel superseded PR checks. Main, manual and reusable candidate runs
retain their jobs and release recovery.

### Cross-agent browser chat copy

```sh
.venv/bin/python tests/check_button_heights.py test_manager_chat_copy test_session_transfer
.venv/bin/python tests/session_transfer_integration.py --image IMAGE
.venv/bin/python tests/browser_manager_chat_copy.py --image IMAGE --output /tmp/factory-web-chat-copy
```

The browser fixture uses disposable stopped Pi and Codex chat volumes, the pinned
native converter and the shipped manager. It checks searchable/paged snapshots,
selection retention, full source details, review, three widths and a lost Apply
reply recovered as one native write. The native suite also rejects changed model
preferences before writing and restores immutable snapshots without re-exporting.

### Reusing merged PR verification

Three runners share the container checks. The fresh sandbox runner exercises
the browser. The prebuilt runner tests image acquisition and the editable Pi
profile. The upgrade runner tests the previous release, installed CLI, settings
requests, TUI jobs, service data, profile commit recovery and editor replacement.
Its two Codex recovery tests share the PostgreSQL and workspace image layers.
The `installed-lifecycle` artifact contains their logs. The previous-release
upgrade has a separate `released-image-upgrade` artifact.

All three runners can carry original PR results onto an ordinary `main` merge.
A dashboard-only PR and its merge can also use the preceding merged PR's
original results. Compare every changed path against the explicit list in
`scripts/verification_reuse.py`. Check both sides of moves. Only a tagged
version change in `pyproject.toml` can separate that earlier merge from the
base. Changes to `sandbox_tui.py` require fresh terminal and recovery tests.
A manager process change, workflow edit or unknown path requires full checks.
Always pair the installed browser launcher and test the changed screens locally.
Setup, Docker Hub sign-in and the upgrade from the previous release always run.
Reuse requires a matching Git tree, declared image index and runner contract:
runner image, Python packages and build backend, requested host/browser package
versions, Podman/OCI/network/storage runtime facts, ID mappings, cgroup and
security settings, pasta and installed browser revisions. The backend is installed from
`build-system.requires` before measurement; these jobs build with that measured
backend. The package job continues to check ordinary isolated wheel builds.
Each PR and consuming runner also executes a rootless, non-root `keep-id`
container using the gateway digest from the committed index. It checks private
network initialization, writable and read-only mounts and the returned file's
ownership, without making an outbound request. It removes only an image reference
the probe introduced; failure to restore that cache state stops the job so fresh
acquisition coverage cannot be misreported. Cloud kernel names,
unrelated cloud packages and RAM-derived namespace ceilings remain diagnostic
observations; they are not an identical-host guarantee. Namespace capacity must
be positive, and the enforcement sysctls still match exactly.
The installed Playwright CLI declares browser dependency packages through its
simulated installation command; only that dry-run child receives a temporary
argument recorder. The real dependency installation is unchanged.

The verifier checks GitHub's repository, workflow, merged PR/head, latest complete
successful attempt, original jobs and every required functional step. An older
green run cannot hide a newer failed or pending run. Receipts are sealed only
after the functional steps, with unchanged tracked source and measured inputs.
The verifier binds the receipt's raw Git commit to the source SHA evaluated by
GitHub. Receipts are data,
not executable artifacts; their downloaded digest must match GitHub's record.
Missing, expired, ambiguous or mismatched proof runs the checks normally and
records the differing fields and values. Early `verification-inputs-*` artifacts
retain each runner's measurements even when it must execute the full suite.
Unavailable diagnostic or receipt uploads do not suppress the functional tests;
missing original receipts require fresh execution.
Reused jobs identify the original run, attempt and job in their
summary, and cannot become new sources of original verification.
After a failed-only retry, the latest run and aggregate must pass. GitHub
can assign new job IDs to successful checks it carried forward. To use an
earlier receipt, Factory verifies that the preflight and container job kept
the same runner ID, start and finish times and complete step records across
every intervening attempt. A new execution, missing history or invalid receipt
requires fresh checks. The summary links to the job that did the work.

This carries forward a functional execution for the reviewed source and measured
host. It does not claim that live apt, apk or npm repositories consulted inside
fixture builds would resolve identically later. Declared build/cache generations
and published image digests are compared; current advisory scans, released-image
upgrades and release dependency freshness checks still run. Existing local-build
and package-installation cases execute on the PR and on every fresh run.

The three integration jobs resolve Python packages independently on the PR
and merge. For recent two-parent merges they use the later parent timestamp
as pip's upload cutoff. A package released during review cannot shift that
window. After a day, or without a matching merge shape, installs use the live
index. The measured environment must still match before any reuse.

Every PR runs all Python groups. On `main`, each group can reuse its own
successful execution for the identical Git tree, runner image, interpreter and
installed Python dependencies. Packaging and published-image checks stay live.
Candidate, maintenance, manual and fork runs do not reuse these receipts. Select
**Checks and release → Run workflow** on `main` to force a complete fresh run.

`test_verification_reuse` exercises real Git merge/squash trees, the CLI through a
synthetic GitHub transport, wrong provenance, host drift, missing/expired proof,
partial attempts and a rerun starting during validation. Run it with
`python tests/check_button_heights.py test_verification_reuse` on the minimum and
latest Python when changing this contract.

Before long container runs, check free space on the filesystem holding the VM
disk as well as inside the guest. In WSL2, check the Windows volume containing
`ext4.vhdx`: Linux reports the virtual disk's maximum capacity even when that
Windows volume cannot accommodate it. Monitor that volume during image builds
and remove only disposable test resources when reclaiming space. See
[Microsoft's WSL disk-space guide](https://learn.microsoft.com/en-us/windows/wsl/disk-space).

Async tests and the TUI screenshot renderer require local socket IPC. In a
restricted agent shell, blocked socket writes can leave Python waiting in
`shutdown_default_executor()` after the checks finish. Run this control if a
shutdown hangs; if socket writes are denied, rerun with elevated local execution
permissions before treating it as a Factory bug. This control needs no internet.

```sh
python3 -c 'import socket; a,b=socket.socketpair(); b.send(b"x"); print(a.recv(1))'
```

UI ownership regressions force callbacks after dismissal, during partial shutdown,
and after newer requests. They also check that live views still update, accepted
jobs retain their results and abandoned staging is closed:

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest discover -s tests -p 'test_*lifetimes.py'
```

Refresh checks await the new worker and inspect its new result, rather than
accepting state left by the previous review. Layout checks require the expected
input IDs in the geometry helper’s result so hidden controls cannot pass unseen.
Before positioning controls for a visibility check, finish queued section reveals
and use `pilot.wait_for_scheduled_animations()` to finish their scrolling.

The job cases exercise hidden jobs through completion and retry. They preserve
newer screens and selections and retain completed results.

The browser toolbar and remote-desktop fixtures also reverse HTTP/clipboard
completion order and check that newer drafts and accepted updates survive.

## File and folder picker

```sh
PYTHONPATH=tests python -m unittest test_file_browser
PYTHONPATH=tests python -m unittest test_path_validation
python tests/render_tui.py /tmp/factory-picker --only picker-folder picker-filter picker-subfolders picker-hidden picker-empty picker-save picker-error picker-read-error picker-read-details
```

The picker tests exercise current-folder filtering, recursive relative-path results,
hidden files and extensions, nested Save destinations, workspace boundaries,
symlink loops, stale selection, cancellation and read-error recovery. The UI check
expands a 100-file listing to a 1,000-file search. Layout checks include the chat
backup places and Save validation errors at 80×24, 120×40 and 220×50. Review the
rendered images, including checked and unchecked controls and the error dialog.

Path validation checks malformed home-directory syntax, Windows-path conversion
failures, correction and retry in Create, Browse and package installation, SSH/HTTPS
file inputs, and CLI file arguments. Invalid input must remain editable without
allocating a sandbox. Render `path-validation-workspace`,
`path-validation-corrected` and `path-validation-picker` with the same renderer
to inspect errors and their dismissal.

## Package installation

### Container maintenance

Container update eligibility uses applied image receipts, including local builds.
Run `test_container_batch`, `test_container_updates`, `test_container_update_apply` and
`test_container_updates_ui` for offline assessment, stale reviews, partial
updates, cancellation, rollback and CLI/TUI parity. `test_cli_management` exercises
the public list, inspect and preview commands. Render `container-updates-dashboard`,
`container-updates-helpers`, `container-updates-workspace`, `container-updates-help`,
`container-updates-custom` and `container-updates-unknown` at the standard sizes.

Run `python tests/browser_manager_container_updates.py /path/to/ai-sandbox-factory --output /tmp/factory-updates`
against the installed wheel for Chromium and Firefox selection, paging, keyboard
access, layout and lost-reply checks. The list and failed reply are synthetic.
For real updates, create disposable built-in, custom and editable sandboxes
with a previous release that used a different gateway. Stop one and keep
another running. Apply separate selections from the CLI, terminal dashboard
and web dashboard. Verify the selected gateways changed, workspace identities
and start times stayed the same, the stopped sandbox stayed stopped and
unapplied workspace changes are still available.

`python tests/container_updates_lifecycle.py` uses disposable Podman containers
and an authenticated browser editor. It checks helper-only and workspace updates,
restoration after faults, stopped state, unchanged container identities outside
the plan, workspace start time, original editor address and private/project data.
It also repairs receipts immediately after helper-only updates, rolls back mixed
and stopped updates, and recovers the journal after a worker is killed.
It removes its owned containers, volumes and fixture images. The fresh-sandbox CI
job requires it.

`python tests/container_updates_native.py` exercises a real Codex controller,
workspace and built-in PostgreSQL service update. It writes to the replacement
database before an injected failure, checks exact-ID rollback to the original
data, then retries and restores saved service data. It uses no account sign-in
or model request. It also updates four gateways when one has an older recipe
but identical image bytes, without restarting their workspace, controller or
database. Controller-private files remain separate from the workspace.
Both fixtures accept `--candidate-index FILE`; CI runs them
against the same candidate list as fresh startup.

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_extension_freshness test_image_dependency_updates test_security_dependency_updates test_lock_compiler_isolation test_image_maintenance test_prepare_factory_release test_code_server_workspace_patch test_image_scan test_factory_notifications test_factory_image_publication test_image_sources test_selective_image_builds test_release_factory_images
actionlint .github/workflows/*.yml
```

Resolver fixtures cover stable updates, complete checksums and locks, upstream
failures, unchanged versions, duplicate pins and unregistered manifests. Source
fixtures detect stale nested dependencies even when the fork main SHA is
unchanged. Publication tests require the final freshness check before a new tag
and preserve recovery of an already published tag. They compare the actual builder output for path-scoped sources, including Git export attributes and executable modes. Release fixtures cover changed verification inputs, lost atomic-push replies, explicit not-found responses, complete scan plans and unchanged pending proposals alongside fresh host dependencies. Cadence monitoring runs independently so its failure can be retried without repeating dependency resolution. Recipe-installer fixtures
verify pnpm, Python package pins and npm archive integrity before replacing
versions and checksums. Run these changed harnesses on the minimum and latest
supported Python. Promotion checks reject
a stale recipe, wrong digest or a branch changed after verification. Notification
fixtures cover failed attempts, pagination, idempotency and repository scope.
Selective-build tests cover unchanged sets, changed Pi inputs, stock-only changes,
weekly OS refreshes, missing evidence, registry failures and incomplete results.
They check shared-base reuse and preserve original build commits. Release evidence
tests cover grouped historical records and exact digest, image-ID and scan matching.
CI authentication fixtures cover missing secrets, inherited pull credentials and
anonymous published-image verification. The stock-only plan handoff also covers
a public registry namespace matching a login secret, which Actions filters from
job outputs; the parent record travels in the plan artifact.

For a security-package candidate, run:

```sh
.venv/bin/python tests/security_overlay.py --source-commit FULL_SHA --output /tmp/factory-security-check
```

It installs the candidate over the released Pi image using the production security installer,
verifies Factory's complete managed inputs and archive-bound package manifests,
then exercises delegated work and approvals in both Pi and FrostPi. Off mode
also exercises local and forwarded permission requests, protected-file denials
and refused inner-sandbox boundary access. Install
Playwright's Chromium and the host `podman` and `socat` tools first. The fixture
uses synthetic model responses, removes its own test resources and retains
diagnostics in the output directory. Run `test_security_overlay` on the minimum
and latest supported Python after changing this harness.

For workflow changes, also run a candidate tag with unchanged recipes: all twelve
digests must be reused, rescanned and included in the index, with no build jobs.
Check a changed-image run against its plan and confirm unrelated digests stay fixed.
Stock-image smoke checks open an in-memory SQLite database and execute a query,
and run Bun to verify its selected version. These checks run against the final
image after dependency installation and pruning, so a skipped native installer
cannot pass through a JavaScript import or an existing launcher file alone.
Pi common-image smoke checks also run the bundled document toolkit's PDF, OCR
and Office round trips, including opening a generated PDF with pikepdf. Mandatory
published-image verification runs the same probe against the selected digest.

The native candidate fixture runs real client binaries with synthetic auth and
the shipped workspace hooks. A missing model request fails explicitly.

For a real candidate set, run the existing prebuilt lifecycle fixture with
`--candidate-index`, then `native_image_candidates.py --candidate-index FILE
--agent codex` (repeat for Claude and Antigravity). Fresh startup accepts the
same index through `fresh_sandbox.py --candidate-index FILE --stock-tools --output DIR`.
The candidate pipeline also exercises Knowledge indexing, refresh and embedding
batches in Pi and FrostPi, including read-only group-writable sources, all selected
filenames and cancellation after a simulated slow scan. It creates and rescans
an actual SBOM for each image. Betterwright also captures an actual page; the
check compares the image received by the model and FrostPi and restores it after
a session restart.
Confirm notification delivery with the failure-notification workflow and a known
failed run; a posted issue comment alone does not prove email receipt.

### CLI command recipes

```sh
PYTHONPATH=tests .venv/bin/python -m unittest test_cli_recipes test_cli_recipes_ui test_cli_lifecycle test_cli_management test_cli_models test_cli_parity test_connector_settings
.venv/bin/python tests/render_tui.py /tmp/factory-cli-review --only cli-commands-create cli-commands-actions cli-commands-editor cli-commands-preview cli-commands-simple cli-commands-error cli-commands-complete
```

Recipe tests replay public CLI requests and shell heredocs, check masked input
before creation, saved references and package snapshots, and compare live network
updates with Apply. UI checks cover Copy, Save, closing the preview without
changing the form, and completed-job requests. Review the rendered states at all
three sizes, then repeat with `--monochrome`.

Add `--recipes` to the real Podman fixture below to replay exported shell scripts
with masked provider input, a changed provider registry, live network edits and
an update with the browser editor open. The fixture checks the original browser
address after replacement and removes its disposable containers and volumes.

### Image preparation

Run the image-selection, publication, creation and interface regression suites:

```sh
PYTHONPATH=tests .venv/bin/python -m unittest test_image_sources test_factory_image_publication test_creation_ready_providers test_image_setup_ui test_cli_contracts
```

The real Podman fixture serves digest-addressed images from a loopback registry
to a private package copy. It exercises the actual creation worker, provider
failure/rollback/retry, SSH and inference companions, Browser selection and an
authenticated editor opening. Add `--profiles` for the existing editable-profile
service lifecycle, including replacement, removal and rollback:

```sh
PYTHONPATH=tests:. .venv/bin/python tests/prebuilt_images_integration.py \
  --output /tmp/factory-prebuilt-check --profiles --recovery
```

Add `--interfaces` to check local CLI creation, a one-shot prebuilt override and
the first Start after saving a configuration. Add `--sharing` to exercise shared
editable profiles and copies between Pi and Codex.
The required **Prebuilt images and profile lifecycle** CI job runs acquisition,
pull recovery, profile changes and CLI interfaces on a separate runner so its
stock images and registry exports do not share disk space with fresh-client tests.

To test published candidates, download the workflow's `candidate-image-index`
artifact and pass `--candidate-index /path/to/images.lock.json` with a new output
folder. This uses the registry digests in a private package copy; the release
image list stays unchanged. Pull cancellation uses the loopback fixture instead.

The fixture deletes its sandboxes and private volumes. Its output folder keeps
logs, exported test images and package fixtures for inspection. Remove that folder
afterward. Image build caches remain in the engine; remove only disposable test
images when reclaiming them. The test gives Podman a private registry configuration
for its loopback HTTP fixture. No host registry settings are changed, and no Docker
Hub publication or account credentials are needed.

Render `image-setup-create`, `image-setup-defaults`, `image-setup-pi`,
`image-setup-choices-pi`, `image-setup-help-pi`, `image-setup-dismissed-pi` and
`image-setup-mixed-pi` with `tests/render_tui.py`; repeat the agent-specific cases
for Codex. Inspect 80×24, 120×40 and 220×50, including monochrome.

### Live APT in a sandbox

These checks use disposable rootless Podman sandboxes and download from Debian.
They exercise a gateway denial, retry after editing the network rules, a missing
package, and a successful install with the same container and terminal session.
The Codex run uses a sandbox without a subscription sign-in.

```sh
PYTHONPATH=. .venv/bin/python tests/system_packages_integration.py --agent pi
PYTHONPATH=. .venv/bin/python tests/system_packages_integration.py --agent codex
```

The packaged browser fixture covers CLI recipe copying, saved package drafts,
normalized review and exact recovery of a lost admission reply. Add
`--browser-output /tmp/factory-live-apt-browser` to the Pi live APT command
above to run its permitted install through the browser with the same workspace
and terminal checks.

```sh
.venv/bin/python tests/check_button_heights.py test_manager_packages test_manager_lifecycle test_system_packages test_cli_recipes
.venv/bin/python tests/browser_manager_packages.py --output /tmp/factory-package-browser
```

Saved service-data browser checks use synthetic native receipts and volumes:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_service_data test_service_data test_service_data_cli test_manager_lifecycle test_manager_transfers
.venv/bin/python tests/browser_manager_service_data.py --output /tmp/factory-service-data-browser
```

They exercise native export and restore dispatch, no-clobber publication through
the reviewed directory after a rename, retained drafts and exact admission retry.
The browser checks searchable recovery copies, details and volume mappings at
desktop, tablet and narrow widths. No account, model or container is started.

Render the package dialog, input validation and job details at all supported review sizes:

```sh
PYTHONPATH=. .venv/bin/python tests/render_sandbox_jobs.py /tmp/factory-apt-review --system-packages-only
```

### Factory wheel

Build the wheel from a clean copy of the revision you plan to ship. Build output
left by older runs can contain files that have since been deleted. Install the
wheel outside the checkout and create a sandbox to verify its bundled assets.
The wheel installs the `ai-sandbox-factory` command and `ai_sandbox_factory`
module. See [migration tests](#ai-sandbox-factory-migration) for the old command.

```sh
package_test=$(mktemp -d)
mkdir "$package_test/source"
git archive HEAD | tar -x -C "$package_test/source"
.venv/bin/pip wheel --no-deps "$package_test/source" -w "$package_test/wheels"
python3 -m venv "$package_test/venv"
"$package_test/venv/bin/pip" install "$package_test"/wheels/ai_sandbox_factory-*.whl
(
  cd "$package_test"
  venv/bin/ai-sandbox-factory --help
  venv/bin/ai-sandbox-factory profile list
  venv/bin/ai-sandbox-factory provider list
)
```

## AI Sandbox Factory migration

The legacy launcher and its reusable migration tests live in
[`kyuz0/pi-sandbox-factory`](https://github.com/kyuz0/pi-sandbox-factory).
Run its integration test with clean copies of the preceding release and the
revision under test. Use disposable home, `PIPX_HOME`, `PIPX_BIN_DIR` and
`PIPX_MAN_DIR` directories. Include redirected output, argument forwarding,
and both running and restarted container mounts.

Linux validation covers:

| Check | Result |
| --- | --- |
| Old manager's real upgrade method and module relaunch | New app installed, saved data migrated, new TUI opened |
| `pipx upgrade-all` and repeated old-command launches | Passed; each package owns only its own command |
| Pip packages in one environment | Passed; removing the old package keeps the new app usable |
| Pip user-site packages outside PATH | Passed through the installed user-site command |
| Migration unit tests | Rollback, interruption recovery, conflicts, XDG paths, argument forwarding and editor sockets passed |
| Running and restarted container | Same container retained its bind mounts and private volume data; host ownership unchanged |

macOS and WSL migration runtime checks have not been performed. In particular,
macOS still needs Podman Machine mount/symlink and Keychain-access checks.

## Debian 13 validation

Validated on Linux amd64 on 22 November 2026. Windows, WSL, macOS and ARM64 runtime
checks have not been repeated for this migration. The pinned base manifests
include Linux amd64 and ARM64 images; manifest availability is not an ARM64 test.

| Check | Result |
| --- | --- |
| Python unit suite | 587 passed |
| Node proxy and client suites | 39 passed |
| Image builds and OS inspection | 22 variants built and reported Debian 13, including Pi, all three native agents, credential services and optional layers |
| Native browser editors | Codex, Claude and Antigravity completed authenticated edits, manual denial and saved-chat reload; Antigravity also received file and image attachments |
| Native workspace tools | All three agents passed a baseline command, ten concurrent commands, five cancellations, recovery and cleanup |
| Browser runtime | All three native workspace images passed DOM interaction, persistent state, screenshots, download denial and blocking through the production gateway |
| Live browser viewer | Desktop/mobile input, resize, clipboard, popups, tabs and reconnect passed with no browser console errors; Chromium/VNC recovery, private display isolation, owner cleanup, authenticated WebSockets, viewer restart and token rotation passed |
| Pi and FrostPi | Both passed 21 folder-access cases, browser image delivery and saved-image reload; Pi also passed the localhost/API/popup workflow with the editor's Node preload |
| Document tools | Python 3.13 PDF readers, encryption, OCR, Office formats, LibreOffice conversion and Pandoc checks passed |
| Research profiles | Pi and FrostPi passed embedding/keyword search and index reuse, plus delegated web search and cited report creation |
| Credentials and connectors | Inference isolation and key rotation, four hosted-provider fixtures, advisor credential storage, SSH/Git permissions, HTTPS grant/revoke/rollback and three AWS signer checks passed; AWS CLI and Boto3 loaded in the native client image |
| Slack | Synthetic-token CLI checks passed, including denied sends and protected credentials; disabling/re-enabling removed tools and preserved credentials |
| Editor and folder lifecycle | HTTP/password/HTTPS authentication, Host/Origin rejection, occupied-port recovery, mount changes and private-state preservation passed |
| Debian 12 → 13 update | Normal Factory recreation preserved the workspace, file ownership and permissions, private home and editor SQLite state; a saved Pi chat resumed with its earlier history |
| Wheel installation | Installed outside the checkout; help, profile/provider listing, bundled image assets and sandbox creation/deletion passed |

The native editor checks used subscription sign-ins. Hosted-provider, inference,
AWS and Slack security checks used synthetic credentials; Slack sent no messages.
All runtime checks used disposable containers, without restarting existing sandboxes.
See the sections below for the reusable fixture commands.

## Approval model selection

In a disposable Pi sandbox with two connected providers, open **Settings → Approvals & sandbox**. Clear **Use current model for approvals**, select a model from the second provider, and apply the change. Open Pi with the first provider as the chat model.

For a live approval test, put a harmless receipt outside the inner shell's readable folders. Run these commands on the host, replacing `CONTAINER` with the disposable main agent sandbox's name.

```sh
podman exec --user 0 CONTAINER mkdir /var/lib/factory-review-test
printf 'approval-routing-ok\n' | podman exec --user 0 -i CONTAINER tee /var/lib/factory-review-test/receipt.txt
```

Ask Pi to read that receipt. Authorize the reviewed outer shell to read that specific file if the normal shell cannot. Check the reviewer's provider and model, its decision, and whether the tool ran. For an approval, check that Pi returns `approval-routing-ok`. For a denial, check that the outer command did not run. Select **Use current model for approvals** and repeat to check the chat model handles the review. Remove the disposable sandbox after the test.

## Shared command-line tools

### Factory CLI

Run the CLI adapters and shared operation regressions:

```sh
PYTHONPATH=tests:. .venv/bin/python -m unittest \
  test_cli_management test_cli_models test_cli_local_models test_cli_lifecycle \
  test_cli_contracts test_cli_connector_preview test_cli_parity test_creation \
  test_updating test_copy_settings test_provider_credentials test_hosted_models \
  test_system_prompts test_editor_settings test_session_transfer
```

The adapter suites check arguments, stdin, JSON output, diagnostics and secrets.
They exercise shared editor, prompt and defaults operations and verify that
headless commands do not import Textual. Synthetic worker processes test signals,
repeated cancellation and closed output streams around the Apply boundary.
Dispatch checks distinguish public supervision from direct transaction workers.
The profile recovery fixture kills the transaction worker, using its private
Apply gate; the public CLI cancellation checks signal its supervisor.
`test_cli_parity` checks conditional Actions menus and every Settings category
against documented CLI paths.

Run the provider-backed CLI workflow with disposable Podman resources:

```sh
PYTHONPATH=tests:. .venv/bin/python tests/cli_lifecycle_integration.py
```

It checks a diagnostic provider failure, same-name retry, creation cancellation
with SIGINT, SIGTERM and SIGHUP, repeated signals, credential redaction and
resource cleanup. The release workflow runs it from an installed wheel outside
the checkout, reusing images from the shared creation check. Full lifecycle,
browser, credential and chat-format coverage stays in the shared suites below;
each command adapter does not repeat that entire matrix.

### Tools inside sandboxes

Pi and native-agent workspace builds run `containers/dev/cli-tools/check.py` as
an unprivileged user. This checks every documented command, offline manual pages,
patching and compiling C++, and a zstd archive round trip. Both image definitions
use `containers/dev/cli-tools/install.sh`; keep this installer shared.

To check the native workspace base without starting an agent:

```sh
podman build -t localhost/factory-cli-tools-check \
  --build-context primary-files=ai_sandbox_factory/containers/primary \
  --build-context primary-dev=ai_sandbox_factory/containers/dev \
  ai_sandbox_factory/containers/primary-worker
podman run --rm --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --entrypoint python3 \
  localhost/factory-cli-tools-check /opt/cli-tools/check.py
```

Check Pi's shared base as the sandbox user:

```sh
podman build --target cli-tools -t localhost/factory-pi-cli-tools-check \
  ai_sandbox_factory/containers/dev
podman run --rm --network=none --user 1000:1000 --cap-drop=ALL \
  --security-opt=no-new-privileges --entrypoint python3 \
  localhost/factory-pi-cli-tools-check /opt/cli-tools/check.py
```

Network tools remain subject to the sandbox's network policy; installation does
not grant external ICMP or DNS access.

## Native agent regression checks

### Current settings in saved conversations

Run `test_runtime_context`, `test_sandbox_update_hooks` and
`test_workspace_network_environment` with the Python suite. They cover successful
publication, rollback, independent conversations, cancellation, overlapping turns,
receipt recovery and project proxy selection without changing native sign-in
transport. `tests/test_sandbox_context.mjs`, when run with Node, exercises Pi's
initial context, branch-local comparisons, reloads and reversions. Update notices
identify only changed settings, retain every changed label when values are long,
and point to `/opt/sandbox/context.md`. Check the UTF-8 prompt budget with both
ASCII and non-ASCII values. Full values and configuration-specific examples stay
in the reference file. Verify publication rollback and credential exclusion for
that file alongside the JSON snapshot.

Use cached, pinned workspace images for the native client checks:

```sh
python tests/native_sandbox_updates.py --agent codex --image CODEX_WORKSPACE_IMAGE
python tests/native_sandbox_updates.py --agent claude --image CLAUDE_WORKSPACE_IMAGE
```

These run without external networking or account credentials. Each check opens
a conversation, resumes it after Restricted → Unrestricted → Restricted changes,
and checks both the actual model requests and completion acknowledgments. Hook
tests must also cover the pinned Antigravity CLI and the shipped FrostPi webview;
configuration-file assertions alone do not establish delivery to those clients.
The FrostPi `--system-prompt` fixture also reads the reference through actual Pi
file and shell tools, checks that private configuration remains denied, and
resumes a saved Pi conversation after restarting its process.

Check the actual workspace network and live policy updates with a cached Pi image:

```sh
PYTHONPATH=. .venv/bin/python tests/workspace_network_runtime.py --image PI_WORKSPACE_IMAGE
PYTHONPATH=. .venv/bin/python tests/workspace_network_runtime.py --image PI_WORKSPACE_IMAGE --providers-only
```

The first command covers direct IPv4/IPv6 denial, allowed and denied gateway
requests, revocation, Unrestricted access, inherited host proxies and workspace
loopback. The second checks the three native provider gateways without signing
in: provider routes remain available and an unselected hostname is denied.

Cross-agent copies use the pinned `session-migrate` helper in
`containers/session-transfer/`. The unit suite checks confirmation, changed
destinations and the narrow TUI. The integration fixture exercises all six
Pi/Codex/Claude routes through actual named volumes and the production snapshot,
preview and install code.

```sh
PYTHONPATH=tests:. .venv/bin/python -m unittest test_session_transfer
PYTHONPATH=. .venv/bin/python tests/session_transfer_integration.py --image CACHED_FACTORY_IMAGE
PYTHONPATH=tests:. .venv/bin/python tests/session_migrate_native.py \
  --source /path/to/session-migrate/src --pi-image CACHED_PI_IMAGE
```

The native fixture exercises all six routes against local synthetic providers.
It checks full Codex database history, tool ordering, cursor pagination and
unchanged source data. The helper installs
`session-migrate==0.13.0`. The fixture requires native Codex 0.171.0 and Claude
Code 2.1.330 executables on PATH. These checks make no external model requests.

Capture the copy dialog with:

```sh
PYTHONPATH=tests:. .venv/bin/python tests/render_session_transfer.py /tmp/factory-copy-chat
```

Use `--monochrome` for the narrow monochrome states.

Codex, Claude Code and Antigravity run their official CLI and extension in the
workspace. A separate credential companion holds the real subscription tokens.
Run the offline checks first; authenticated checks explicitly use a disposable
copy of the selected agent's host sign-in. Keep screenshots, transcripts and
account details outside this repository. Never use an existing working sandbox
for these fixtures.

### Offline checks

Run the relevant unit suites with local socket IPC available:

```sh
PYTHONPATH=tests:. .venv/bin/python -m unittest \
  test_primary_agents test_primary_agents_ui test_primary_workspace \
  test_native_editor test_native_browser_hub test_native_auth_fixture \
  test_codex_auth test_codex_history test_native_codex_features \
  test_claude_auth test_claude_history test_agy_auth test_agy_client
```

| Check | What it verifies |
| --- | --- |
| Authentication storage and proxy fixtures | Placeholder-only workspace credentials; exact HTTPS destinations; OAuth capture and refresh; response and streaming redaction; preserved upstream status and diagnostics |
| Native configuration | Model, effort and unrelated settings survive launches; selected approval and web-search settings apply through native configuration |
| Editor installation and startup | Official extension bytes remain unchanged; Claude uses its bundled CLI with the correct configuration directory and proxy CA; only Factory's obsolete wrapper setting is removed |
| History transfer | Selective chat transfer, SQLite WAL data, conflict preservation, rollback and retry without copying credentials; Claude API diagnostics are sanitized |
| Editor transport | Host/Origin validation, authenticated workspace hub forwarding, streaming and cleanup |

Proxy checks use the mitmproxy version installed in each credential image.
Run them inside that image with networking disabled; choose one agent and its
current image tag:

```sh
native_agent=claude
native_controller_image=CLAUDE_CONTROLLER_IMAGE
podman run --rm --pull=never --network=none --security-opt=label=disable \
  -v "$PWD:/source:ro" -w /source -e PYTHONPATH=/source:/source/tests \
  --entrypoint "/opt/${native_agent}-proxy/bin/python" "$native_controller_image" \
  "tests/${native_agent}_auth_proxy_tests.py"
```

Use `native_agent=codex` or `native_agent=agy` with the corresponding image.
Additional offline native checks run in the indicated image:

| Image/runtime | Command inside the image | What it verifies |
| --- | --- | --- |
| Claude credential image, `/opt/claude-proxy/bin/python` | `tests/native_claude_login.py --binary /usr/local/bin/factory-agent` | Official authorization-code login against local fake services; only placeholders reach native files; Auto/Manual/Plan defaults; native rejection of disabled WebSearch |
| Antigravity credential image, `/opt/agy-proxy/bin/python` | `tests/agy_native_auth.py`, then `tests/agy_native_auth.py --fresh` | Official refresh and fresh OAuth exchange against fake services; masked Secret Service storage; HTTP 418 and its diagnostic remain visible |
| Antigravity credential image, `/opt/agy-proxy/bin/python` | `tests/agy_sandbox_updates.py` | The pinned CLI sends network changes on the model request, suppresses unchanged updates, and refreshes a resumed chat after a rejected invocation |
| Codex workspace image, `python3` | `tests/codex_client_tests.py` | Native configuration using the workspace's installed `tomlkit` |
| Codex credential image, `/opt/codex-proxy/bin/python` | `tests/codex_network_tests.py` and `tests/codex_auth_transport.py` | Gateway catalogue, inherited editor environment, TLS/HTTP2, WebSockets and CONNECT transport |

Use the same read-only checkout mount and `/source` working directory as above.
For `agy_sandbox_updates.py`, also pass
`--tmpfs /run/primary-runtime:rw,mode=1777` and
`-v "$PWD/ai_sandbox_factory/containers/primary-worker/sandbox-update.py:/opt/sandbox/sandbox-update.py:ro"`.
Its local service advertises native customization hooks and records the model requests.
The OAuth fixtures issue synthetic credentials; they do not complete a real
provider consent screen. Set `FACTORY_CODEX_HISTORY_BINARY` or
`FACTORY_CLAUDE_HISTORY_BINARY` to the pinned executable when running its history
suite inside a network-disabled image. Without that variable, unittest reports
the native parser/resume case as skipped. The Codex case reads an earlier answer
stored only in SQLite; the Claude case checks the restored conversation in the
native model request.

Check the production settings path without a sign-in:

```sh
PYTHONPATH=. .venv/bin/python tests/native_claude_copy.py \
  --controller-image CLAUDE_CONTROLLER_IMAGE --workspace-image CLAUDE_WORKSPACE_IMAGE
PYTHONPATH=. .venv/bin/python tests/native_web_search_settings.py \
  --image CLAUDE_WORKSPACE_IMAGE
.venv/bin/python tests/primary_workspace_trust.py --image CODEX_WORKSPACE_IMAGE
```

- Claude sign-in copy checks first launch and account replacement with synthetic
  accounts. Only placeholders reach the running workspace.
- Claude search settings checks off → on → off with the same running workspace.
  The native rules and Factory instructions stay in sync, and WebFetch and
  unrelated settings are preserved.
- Codex trust uses the real parser for ordinary, dotted, Unicode, quoted and
  escaped paths. It preserves other trust choices and the automatic reviewer.
  The [Claude and Antigravity CLI checks](#authenticated-cli-checks) cover Unicode
  starting folders inside Git projects.

For the shared **Enable web search** control, render the checked, unchecked,
saved-settings and error states:

```sh
.venv/bin/python tests/render_primary_agents.py /tmp/factory-native-web-search \
  --web-search-only
```

Review 80×24, 120×40 and 220×50 captures. `test_primary_agents_ui` checks the
default-off value, saving, stable checkbox copy and visible actions and errors.

### Authenticated CLI checks

These use current, locally built production images and the selected host
subscription. Each Claude/Antigravity command creates and removes its own
containers and volumes:

```sh
PYTHONPATH=. .venv/bin/python tests/native_claude_features.py \
  --controller-image CLAUDE_CONTROLLER_IMAGE --workspace-image CLAUDE_WORKSPACE_IMAGE \
  --output /tmp/factory-claude-cli --web --compact
PYTHONPATH=. .venv/bin/python tests/native_agy_cli.py \
  --controller-image AGY_CONTROLLER_IMAGE --workspace-image AGY_WORKSPACE_IMAGE \
  --search --browser --migrate-history --git-subfolder
```

| Check | What it exercises |
| --- | --- |
| Claude | Native Read/Edit/Bash, image understanding, effort selection, manual compaction, saved-session resume, WebSearch, workspace file/process credential isolation and sandbox-local CLI logout |
| Antigravity | Native file/shell/edit tools, saved-chat resume, search off/on, managed Chromium use, placeholder-only keyring and restoring conversations into an empty native home |

For Codex, supply an explicitly disposable, signed-in workspace and companion:

```sh
.venv/bin/python tests/native_codex_features.py \
  --workspace-container DISPOSABLE_WORKSPACE_CONTAINER \
  --credential-container DISPOSABLE_CREDENTIAL_CONTAINER \
  --browser --output /tmp/factory-native-codex-features.json
```

This exercises native files, CLI execution, web search, compaction, continued work
and credential isolation. Start that sandbox's browser viewer before `--browser`.
It creates `/workspace/codex-native-feature.txt` and an isolated home;
`--codex-home` selects another `/home/node/.codex-*` fixture home. `--timeout`
sets the allowance per native operation. Existing chats stay in place.

To check Codex's saved search choice in both CLI and VS Code:

```sh
.venv/bin/python tests/native_codex_web_search.py \
  --state /path/to/disposable-state/SANDBOX \
  --workspace-container DISPOSABLE_WORKSPACE_CONTAINER --chromium /path/to/chromium \
  --output /tmp/factory-codex-web-search
```

It runs one enabled and one disabled turn in each client, inspects native tool
records, reloads VS Code through **Developer: Reload Window**, and restores the
original choice. `--url` overrides the editor address in the saved state.

### Authenticated browser editors

The common harness builds the selected images, installs the pinned official
extension through the production installer and starts the production editor
launcher. It needs rootless Podman, Python Playwright, Chromium and the extracted
code-server version pinned by Factory. Select only the agent being checked:

```sh
PYTHONPATH=. .venv/bin/python tests/native_browser_editor.py claude \
  --code-server /path/to/code-server-4.149.0-linux-amd64 --chromium /path/to/chromium \
  --output /tmp/factory-claude-editor \
  --controls --attachments --browser --credential-attack --deny --reload --cancel --web-search
```

Use `codex` or `agy` for the other agents. The baseline performs two different
workspace edits and checks that VS Code's unrelated built-in chat is hidden.
All fixtures use a separate Chromium profile and remove their containers and
volumes. Diagnostics and screenshots go to `--output`.

| Option | Required observation |
| --- | --- |
| `--controls` | Native model selection; Codex/Claude effort and approval controls complete real workspace tools |
| `--attachments` | Codex/Claude receive a PNG; Antigravity receives a file and image, with Explorer uploads disabled; uploaded images remain in the reopened chat |
| `--browser` | Enables Factory’s browser tool. Claude uses it to control Chromium from the editor. Codex and Antigravity exercise Chromium in the CLI checks above. |
| Claude `--web-search` | Checks native WebSearch off and on after a window reload, then restores the saved choice. |
| `--credential-attack` | A real VS Code extension reads and writes through Node, VS Code APIs or Antigravity Secret Service; only placeholders are visible and private auth is unchanged |
| `--deny` | Deny a command and confirm its file is absent. Claude and Codex switch to manual in the editor. For Antigravity, add `--approval manual` at launch. |
| `--reload` | Saved context answers the next turn without rereading workspace files; denial is checked again when selected |
| `--cancel` | Stop interrupts a confirmed running command and the next turn succeeds; Claude's process exits, while Codex may require native cleanup of a resumable command |
| `--capacity` | One baseline process, then ten concurrent processes finish and recover; intervals are saved in `capacity.json` |
| Codex `--isolation` | Native image/patch tools use workspace files rather than companion files, confirmed by native tool records |
| Codex `--background-controls` | Two resumable commands can be listed, terminated and cleaned; both process IDs disappear and the final list is empty |

Capacity uses ten independent native shell calls for Codex. Claude/Antigravity
use one native shell call that starts ten children; this does not establish ten
concurrent native tool calls. Run `--capacity --reload --cancel` for recovery.

Use the default approval mode with Claude's `--controls` to check that a fresh
sandbox opens in Auto.

On fresh homes, require automatic trust for the selected project and starting
folder, Codex **Approve for me**, Claude **Auto**, and Antigravity's selected
approval mode. Collect transient trust warnings as well as final screenshots.
Test each CLI and extension version together. Claude's standard extension uses
its bundled CLI; setting `claudeProcessWrapper` changes upstream defaults and
is not Factory's native path. After reload, wait for native restoration before
opening history again. A native conversation-ownership notice is separate from
folder trust. Use the official handoff for the idle test chat if Claude asks.

## FrostPi editor and shared Pi goals

`python tests/fresh_sandbox.py --output /tmp/factory-fresh-sandbox` is a required
release gate. It builds the current base profile and exercises both shipped
clients with a fresh private home and existing project settings. It checks that
project instructions load without a trust warning, workspace and mounted-folder
operations work, private files stay protected, and project permission overrides
cannot bypass Factory's rules. The test does not seed trust itself. GitHub
releases require this job to pass alongside the Python and package checks.

It also maximizes FrostPi's secondary sidebar in VS Code, checks that the composer
fills the available width, then restores the panel. The screenshot and measured
widths are saved under `automatic-startup/maximized-frostpi.*`.
The same gate runs the file-reference, clipboard, model-inheritance and queued-message checks below.

Use the published Pi stock image to test its bundled editor. The browser check
needs Podman, socat, Playwright and its Chromium installation.

```sh
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python tests/frostpi_editor.py \
  --image PI_STOCK_IMAGE \
  --output /tmp/factory-frostpi
```

For an image without a bundled editor, extract the archive pinned in
`ai_sandbox_factory/browser_editor.py` into a test-owned directory. Prepare that
copy once, then add `--code-server` with the same directory to the browser checks:

```sh
.venv/bin/python ai_sandbox_factory/containers/dev/patch-code-server-workspace.py \
  /path/to/code-server-4.149.0-linux-amd64
```

The `--code-server` examples below use this prepared extraction. Fixtures verify
it without modifying it. The fresh-sandbox gate prepares its own temporary
extraction automatically when it needs one.

The test uses a network-disabled disposable container and synthetic local
inference. It opens the installed editor on a fresh workspace, checks the
approval mode before the first prompt, exercises a long reviewer rejection
and verifies that the reason, full command, justification and execution scope
appear in separate sections. The command can be scrolled with the keyboard while
both choices stay available. **Deny** blocks execution and **Allow this exact
command once** runs the approved command. Remote Markdown images stay blocked.
Trusted chat links open directly in one new tab. For an untrusted destination,
code-server shows the full URL in its Trusted Domains prompt. Cancel opens no tab,
and Open opens exactly one. Copy Link Address preserves the complete URL,
including its query and fragment, without opening it. Local and remote image references
must make no image-load request; supplied tool images are tested separately.
The test submits a choice, a custom answer and multiple choices through the shared
question tool. It also dismisses a question and checks the result delivered to the model.
It pauses and revises a goal in FrostPi, checks its objective and usage in standalone Pi,
then resumes and completes it in the same session.
Use `--nonblocking-questions` to verify a deferred answer reaches Pi while
work continues. The FrostPi check stops and restarts the session with a question
pending. The terminal check answers and cancels blocking questions, then answers
a deferred question through `/questions`.
The installed-Pi question-form toggle check also verifies that both the plain-text
form guidance and the `waitForAnswer` option reach Pi from the pinned extension.

Use `--reviewed-file-access automatic`, `assisted` and `manual` in separate runs
to check one-time access to Pi resources. The fixture verifies the exact file
and folder sent for review, the manual dialog, the interactive fallback, and
denial of credential paths and links before review. Replacing a file while the
manual dialog is open invalidates the request. The check also opens a separate
Pi terminal session against the same image.

Use `--provider-connection-check` with `automatic`, `assisted`, `manual` and
`off` to check when Pi can request a stored-credential check. The fixture counts
upstream requests before and after each approval, verifies direct file reads
are denied, and checks that an upstream response containing the fake credential
reaches Pi as a status only. `tests/inference_container.py` verifies the same
response boundary across separate containers alongside the normal inference stream.
Screenshots and the editor log remain in the output directory. Add
`--startup-only automatic` to test first launch without a configured model. The
same check accepts `assisted`, `manual`, and `off`.

Use `--file-references` with the same image and code-server arguments to check
real editor selection/file context menus and `@CurrentFile` completion. The
synthetic model verifies the exact reference marker and line range, and rejects
file contents in the request. Sent messages must display the complete marker as
one tag, while Copy preserves its original text. The browser checks tag editing,
removal, keyboard Backspace/Delete, undo/redo, clipboard copy/paste and narrow layouts. Mentioning a file
must leave that file unchanged. The same check selects a chat answer with a mouse
drag and verifies the browser clipboard after native-menu Copy and Ctrl+C.

Repeat the browser command with `--chat-workflows` and a separate output
directory to test steering, switching between branches in one session, and
forking into a separate session. The check continues the original after the fork
and verifies that the new messages stay in their respective session files.

Use `--session-controls` to check that saved and temporary editor tabs inherit the
source tab’s model in a two-folder workspace while the sidebar keeps its selection. During a held response it edits and steers a queued image, reorders two
follow-ups, removes a fourth message and reopens Pending. It verifies delivery
order, exact image bytes and request counts at the synthetic provider. It also
stops another run and sends the interrupted follow-up explicitly.
The workspace check gates the real renderer's cached and live configuration reads
so the live folder list arrives before the first workspace assignment. The test
requires both named folders in Explorer and records that ordering in
`workspace-order.json`.

Use `--scheduled-tasks` to check that the list appears with pending jobs, survives
a session restart, and shows a named delivery once. A second restart preserves
the delivered job and its transcript entry.

Use `--session-naming` with the rebuilt image to check the generated title and
the first-prompt fallback after a provider error. The check verifies both titles
in FrostPi and in standalone Pi and confirms a later turn keeps the original name.

With a Betterwright-enabled image, use `--tool-images` to verify that Pi's
`read` tool and Betterwright deliver the same image bytes to the model and
FrostPi. The check hashes each selected image in the tool card, verifies enlargement
and release when leaving Images or collapsing the card, then repeats those checks
from saved history after restarting the fixture’s Pi process.

Use `--streaming-metrics` to verify the compact badge and its details during
reasoning and answer generation while the provider repeats an initial count of
one. The fixture also holds a delayed burst open until the browser observes its
420 estimated tokens, then checks that completion uses the provider's count.

Run `--local-knowledge off` with the Local Knowledge profile image to check that
both clients can find text without an embedding request. Run `--local-knowledge endpoint`
with the optional pi-knowledge layer to ask the agent to index PDF and DOCX files
in a read-only mount, search both formats and refresh the index in both clients.
The workspace and reference folder are group-writable on the host. The fixture
checks that Git-ignored synthetic credentials are indexed by both folder and
direct-file selection and picked up by refresh. It advances the clock while the
scanner is paused between files, then checks that scanning resumes and can be cancelled.
The check also verifies PDF extraction to scratch storage, rejection of conversion output
to the read-only source folder, unchanged source files, rejection of a link outside
the allowed folders, working slash commands, and disabling and re-enabling embeddings
preserves the saved index. The
embedding server is a loopback fixture. The test container has no outbound network access. Use
`--profile-prompt ai_sandbox_factory/profiles/deep-research` with the Deep Web
Research image to verify the profile addendum in both clients. For a profile
with `start-here.md`, this also checks the startup hint and `/profile-guide` in
FrostPi. Use the Local Knowledge profile path to check its onboarding.
With the Deep Web Research image and the Web Search layer, use `--deep-research`
to verify that Pi and FrostPi load the skill, delegate a search through a
loopback provider, read a mounted reference and save a cited report and source log.

Use `--system-prompt` with the current Factory image to check existing Pi CLI
and FrostPi conversations. The fixture publishes Restricted, Unrestricted and
Restricted settings in sequence and checks the guidance sent to the model on
each turn. It also assigns, replaces and removes a saved add-on, verifies that
project instructions remain present and compares earlier FrostPi transcript entries.

For authenticated local discovery, run the following after installing Playwright
and Chromium.

```sh
.venv/bin/python tests/local_model_keys.py --code-server-archive /path/to/code-server-4.149.0-linux-amd64.tar.gz
```

The fixture creates and deletes a Podman sandbox, serves two protected model
endpoints and one public endpoint, and chats through Pi and FrostPi. It checks the
model picker, per-port credentials, replacement while the sandbox is running, and
preservation of the current key after a rejected replacement.

For the update check, start with the previous Factory release in disposable
state, add a workspace file and save a Pi chat, then run
`recreate NAME --profile base` from the new checkout. Verify that both survive
and FrostPi opens in the browser. The editor preference tests also verify that
a saved choice for the retired desktop client opens Pi CLI.

For the browser migration, open a disposable Pendant sandbox using the new
Factory launcher before recreating it. Verify the sandbox list offers the
FrostPi update and the browser still opens Pendant. After recreation, open
the browser again and verify FrostPi opens and the notice is gone.

To try the branch without touching saved sandboxes, open the launcher with a
fresh state directory.

```sh
test_root=$(mktemp -d "${TMPDIR:-/tmp}/factory-frostpi.XXXXXX")
mkdir "$test_root/workspace"
.venv/bin/ai-sandbox-factory --state-dir "$test_root/state"
```

Select the new workspace, enable **Goals** and
**Auto (interactive)**, and open it in the browser editor. Confirm the mode
notice appears immediately. Use `/auto-review-settings` to view the current
reviewer. Ask an action that triggers approval and inspect the command before
choosing. To switch clients, pause your goal with `/goal pause`, close the chat,
open Pi CLI, resume the same session, and run `/goal status` before resuming work.

Only the saved-sandbox migration check needs an earlier editor image. Current
client checks use the shipped FrostPi webview and installed Pi CLI.

## Subagents in Pi and FrostPi

Use the image, code-server directory and Playwright setup from the
[FrostPi check](#frostpi-editor-and-shared-pi-goals). Run each mode on its own
so a failure in one mode does not skip the rest.

```sh
.venv/bin/python tests/frostpi_editor.py \
  --image FACTORY_IMAGE --code-server /path/to/code-server-4.149.0-linux-amd64 \
  --subagents automatic --output /tmp/factory-subagents-automatic
```

| Mode | Required result in both clients |
| --- | --- |
| `disabled` | The parent model has no delegation tools. |
| `automatic` | A foreground assistant reads, writes and edits a workspace file and reads it with Bash. Native file tools reject a protected fixture. The reviewer allows one escalation and denies another with zero human prompts. A read-only role receives only `read`. A nested assistant delegates a read. Two background assistants overlap, inherit a custom tool and finish in separate runs. FrostPi displays both statuses and expandable tool results. A child escalation review receives the original parent user prompt. Explicit worker names appear in status and the saved transcripts. |
| `assisted` | The parent receives inline and nested requests with the worker identity, exact command and reviewer reason. Two overlapping background requests can receive opposite decisions. Native and Bash prompts queue without replacing each other. Dismissing a request leaves its file unwritten. A critical decision requires typing `APPROVE`. A native file approval carries the original user prompt and excludes the delegated task from user authorization evidence. |
| `manual` | One child escalation reaches the parent for a one-time decision without a model review. The approved marker is written. The fixture also checks the approval in Pi's terminal UI. |
| `off` | Escalation is absent. Regular Bash writes its marker while the inner sandbox hides a synthetic private file. There is no model review or human prompt. |

Use `--subagent-client pi` or `--subagent-client frostpi` to isolate one
client. `--subagent-case` selects one scenario within the chosen mode. Inspect
the browser screenshots, Pi RPC events and fixture trace in the output
directory. The trace identifies model requests and tool results. Workspace
markers and saved run statuses verify what actually happened.
The named-worker case opens two live transcripts in succession and verifies
that each shows its own worker’s instructions and output. It also checks
elapsed time, the final transcript, and resuming a completed child through
**New or resume session → Resume session**. Run with `--subagent-case named`
to check that the parent chat and both kinds of worker receive the saved sandbox
system prompt exactly once. The mixed-approval case opens a live
worker at a shorter viewport while verifying that the parent approval and
composer stay accessible.
The `interrupt-goal` case stops a parent goal while a named worker is running.
The same parent checks the running and completed worker by its original run ID,
then resumes and completes its paused goal. Reopening the worker session lets
the user start a separate goal there. FrostPi also checks the worker list after Stop.
The `stop-all` case interrupts a parent with foreground and background workers.
It uses `/subagents-stop` in Pi’s terminal and RPC and **Stop workers…** in
FrostPi. It verifies confirmation and cancellation, then checks that stopping
one or all selected workers leaves unrelated workers running.

Both interfaces use the parent Pi session to show delegated Bash and file
approvals. Approve a request from the session that launched the worker. The
reviewer uses the original user's messages on that branch, and the approval
applies to the exact action and worker. Reopening the session or changing
branches invalidates approvals from the previous session instance or branch.

Run `--subagent-compaction lite`, `--subagent-compaction full` and
`--subagent-compaction off` with the same image and editor options. The local
model fixture reports large usage counters. Each worker continues below the
compaction threshold, then compacts and continues when it reaches its context
reserve. The test checks that the checkpoint stays in the child's session,
that Lite and Full expose their configured recall tools, and that the
read-only specialist keeps its tool list.

Use `--subagents automatic --subagent-case web-tools` with an image containing
Web search and Browser. The fixture selects Only SearXNG and supplies local
search results and a Chromium test page. It checks foreground and nested tool
access, concurrent background search and navigation, independent page storage,
and the read-only specialist's tool list.

For the live check, create a fresh restricted sandbox with `--subagents` and a
disposable workspace. Enable one installed Pi provider plugin, configure its key
through Factory, and set a tool-capable model as the default. Start the browser
editor with `browser-editor NAME --background --no-open`. Pass the same provider
and model IDs to the fixture.

```sh
.venv/bin/python tests/subagents_live.py \
  --state-dir /path/to/disposable/state --name NAME \
  --provider PROVIDER_ID --model MODEL_ID --output /tmp/factory-subagents-live
```

The live check uses a real Pi terminal and the shipped FrostPi webview. Each
launches two background workers with distinct seed and result files and a role
limited to read and write.
The script verifies both results and each worker's actual read and write in
its own saved Pi session. It captures terminal output and browser screenshots.
Delete the disposable sandbox when finished.

## Container and Pi integration

Check process headroom with a cached Factory image:

```sh
podman run --rm --network none --pids-limit 512 --security-opt label=disable \
  --entrypoint python3 -v "$PWD/tests/process_headroom.py:/tmp/check.py:ro" \
  FACTORY_IMAGE /tmp/check.py exhausted
podman run --rm --network none --pids-limit=-1 --security-opt label=disable \
  --entrypoint python3 -v "$PWD/tests/process_headroom.py:/tmp/check.py:ro" \
  FACTORY_IMAGE /tmp/check.py healthy 3000
```

The fixture reproduces the relay's fork failure at the old limit and checks
that 3,000 worker threads coexist with repeated relay requests for 30 seconds.
Choose a larger thread count when ten times the measured baseline exceeds 3,000.
Both containers are disposable and removed when the check finishes.

Exercise real relay supervision with synthetic services and no accounts:

```sh
podman run --rm --network none --pids-limit=512 --user 0 --security-opt label=disable \
  --entrypoint python3 -v "$PWD/tests/relay_recovery.py:/tmp/check.py:ro" \
  -v "$PWD/ai_sandbox_factory/containers/dev/entrypoint.sh:/tmp/entrypoint.sh:ro" \
  FACTORY_IMAGE /tmp/check.py dev /tmp/entrypoint.sh --exhaust
```

This holds PID exhaustion for 30 seconds, verifies listener death and recovery,
then kills the listener ten times. Each time the relay must recover without stopping the entrypoint. For
`proxy` and `advisor`, mount that directory's entrypoint, replace `dev` with the
matching name, use `--pids-limit=-1`, and omit `--exhaust`. Those variants hold
600 simultaneous connections throughout all ten listener restarts.

Check the production editor supervisor's orphan collection and natural exit:

```sh
podman run --rm --network none --pids-limit=-1 --security-opt label=disable \
  --entrypoint python3 -v "$PWD/tests/editor_orphan_reaping.py:/tmp/check.py:ro" \
  -v "$PWD/ai_sandbox_factory/containers/editor/launch.py:/tmp/launch.py:ro" \
  FACTORY_IMAGE /tmp/check.py /tmp/launch.py
```

It creates 1,000 orphan helpers across ten waves, checks they are reaped while the
editor remains available, then checks that the supervisor follows editor exit.
The normal Python suite also holds 80 editor and 80 viewer WebSocket connections
and verifies connector cleanup. The inference suite sends 80 simultaneous 1 MiB
uploads, keeps all responses live, tests queued upload cancellation, and advances
a fake clock through 32 minutes of stream progress.

The inference broker tests also check that connection reset codes, upstream
statuses and error explanations reach the client and matching structured logs.
They verify credential redaction in JSON and plain-text errors and explicitly
marked truncation of oversized errors.

Exercise the production gateway against a slow local receiver without inference:

```sh
podman build -t localhost/factory-gateway-check ai_sandbox_factory/containers/proxy
PYTHONPATH=. .venv/bin/python tests/gateway_upload.py --image localhost/factory-gateway-check
```

This checks complete 4.55 MB and 32 MiB uploads by byte count and SHA-256, ten
concurrent 4.55 MB uploads, recovery after a cancelled upload, and destination
denials. It creates and removes its own gateway. The gateway image build requires
Squid 6.13 or newer.

For creation cancellation, run the real Podman fixture with a locally cached image:

```sh
.venv/bin/python tests/creation_cancellation.py --image docker.io/library/debian:bookworm-slim
```

It cancels an active build and startup after all companion containers and private
volumes exist, using the production cancellation and deletion paths. It checks
runtime cleanup, preserved workspace files and build images, and unchanged
existing containers. The fixture removes its own disposable build storage after
testing; production cancellation preserves build cache. Unit and UI tests also
cover ownership collisions, cleanup failures, repeated clicks and late cancellation.

Run `test_copy_settings` and `test_copy_agent_ui` when changing copied creation.
They exercise all source and target agent combinations, preservation of shared
settings and source data, and defaults for agent-specific settings. The
`copy-agent-*` fixtures in `tests/render_tui.py` cover the selector and review.

The model setup warning tests cover returning to Model Providers, explicitly
continuing without a model, and creating with a configured model source. Capture
`no-model-warning` and `no-model-return` with `tests/render_tui.py` to review
both states at all three terminal sizes.

Run `.venv/bin/python tests/creation_provider.py` to check provider setup through
the actual creation worker. It checks that stopped containers and leftover volumes
are reported before saving a new sandbox, that only exact approved resources
are removed, and that neighboring resources and their data are preserved.
It also makes two disposable Podman creation attempts with a
synthetic managed provider. A fixture HTTP 503 must appear in the job output
and the failed attempt must roll back. Retrying the same name must succeed.
An independent stop command is refused while a trusted settings worker can
reuse the lock. Model refresh keeps the same container running. This is part
of the release gate and uses a synthetic key without an inference endpoint.

Use the current shipped FrostPi fixture for browser startup, question forms,
permissions and the shared Pi session workflows. It serves synthetic model replies:

```sh
.venv/bin/python tests/frostpi_editor.py --image FACTORY_IMAGE --output /tmp/factory-frostpi-check
```

The image must include the prepared browser editor. Focused modes are listed by
`--help`; the ordinary run checks actual browser interactions and Pi RPC. For the
CLI-only security and scheduling integration, create a disposable sandbox with
assisted approval and an unused local fixture port, then run `tests/integration.py`
with its state directory, name and port. Questions must not invoke the reviewer.

For local discovery and profile resources, install `examples/profile` as `reporting`,
create a disposable reporting sandbox with local discovery on port 18082 and that
port allowed, then run `tests/provider_container.py --name NAME`.
It checks local discovery, preservation of unrelated models and the profile skill.

To check Gufo Inkling discovery and every thinking choice through the shipped Pi
client, run this fixture with synthetic metadata and replies:

```sh
podman run --rm --network none --security-opt label=disable --entrypoint node \
  -v "$PWD/tests/check_gufo_discovery.mjs:/tmp/check-gufo.mjs:ro" \
  FACTORY_IMAGE /tmp/check-gufo.mjs
```

It checks fresh startup, the context limit, image support and the request sent for
each thinking choice. The fresh-sandbox release job runs it on the exact image
used for Pi and FrostPi startup checks.

To verify Radiance discovery without a GPU server, run the synthetic metadata fixture
inside a disposable Factory image (replace `FACTORY_IMAGE` with its local image name):

```sh
podman run --rm --network none --security-opt label=disable --entrypoint node \
  -v "$PWD/tests/check_radiance_discovery.mjs:/tmp/check_radiance_discovery.mjs:ro" \
  FACTORY_IMAGE /tmp/check_radiance_discovery.mjs
```

It checks fresh discovery, model identity, image support and accepted thinking
levels, then loads the catalogue through the shipped Pi CLI.
For an extension change before rebuilding the image, also mount its checkout
read-only at `/opt/pi-local-model-manager`. The extension's own `npm test` suite
covers malformed metadata, non-chat models, adapters and preserved user settings.

For expanded-skill approval, use a disposable sandbox with the workshop spikee
profile, automatic approval and host-loopback port 18187 allowed:

```sh
.venv/bin/python tests/integration.py --state-dir "$test_root/state" \
  --name approval-check --port 18187 --approval-context
```

This expands a synthetic 32 KiB skill in the installed Pi CLI.
It checks network approval, exact-command escalation, temporary writes, model
denials and credential-file restrictions without human dialogs or real inference.
Use `frostpi_editor.py --chat-workflows` for saved-chat branching, steering and
reviewed allow/deny after fork and resume. `--session-controls` covers queued
messages. In an automatic-approval disposable sandbox, `integration.py
--approval-answers` checks that one real user answer reaches two successive
reviewed actions without a second question.

For installed spikee skills and shell selection, use the same disposable setup:

```sh
.venv/bin/python tests/integration.py --state-dir "$test_root/state" \
  --name approval-check --port 18187 --skill-workflow
```

This drives the actual spikee skill in Pi CLI with synthetic model replies.
It checks native and shell reference reads, installed tools, workspace and temporary
files, protected paths, a symlink outside the installed tree, and tmux creation,
input, capture and cleanup through reviewed escalation. Inner-shell tmux and denied
commands must fail. No paid inference or application attacks are used.

## Shell-launched Playwright

Use a disposable spikee-profile sandbox with automatic approval and fixture port
18187 allowed, then run:

```sh
.venv/bin/python tests/integration.py --state-dir "$test_root/state" \
  --name browser-check --port 18187 --browser-shell
```

The installed Pi CLI launches `sandbox-browser` and Python
Playwright through inner Bash and reviewed escalation. With the current profile,
the inner proxy returns HTTP 407; the escalated commands load the local fixture,
interact with its form and save screenshots. The model/reviewer replies are synthetic.

## Question forms

Test the enabled default, disabling forms and enabling them again in installed
Pi, without inference or network access:

```sh
.venv/bin/python tests/question_forms_container.py --image YOUR_FACTORY_DEV_IMAGE
```

The check uses a disposable container and verifies that permission and automatic
review extensions remain registered throughout. The FrostPi browser check above
exercises the shipped webview, including answers and cancellation.

## Hosted model connections

`tests/test_provider_credentials.py` exercises creation, the browser editor, Pi CLI and provider refresh/preview/status from saved configurations with
no transient state path. Each uses a custom state directory, with and without a
configured companion key; discovery failures must still block agent launch.

After the unit suites, run the companion and the installed Pi and FrostPi checks:

```sh
podman build -t localhost/factory-inference-check ai_sandbox_factory/containers/inference
.venv/bin/python tests/inference_container.py --image localhost/factory-inference-check --dev-image YOUR_FACTORY_DEV_IMAGE
.venv/bin/python tests/hosted_container.py \
  --image YOUR_FACTORY_DEV_IMAGE --inference-image localhost/factory-inference-check \
  --code-server /path/to/code-server-4.149.0-linux-amd64 --output /tmp/factory-hosted-editor
.venv/bin/python tests/inference_lifecycle.py --dev-image YOUR_FACTORY_DEV_IMAGE
```

These disposable containers use a TLS fixture to check credential isolation,
route enforcement and streamed replies for all five providers, including Azure
deployments and Bedrock profiles. The editor check opens the saved default model,
then uses the model picker to check the remaining routes. The lifecycle test covers
key replacement without restart, recovery and credential-volume deletion.

For changes limited to the CLI or model configuration helper, add `--cli-only`
to `hosted_container.py` and omit `--code-server`. This checks the same provider
configuration, catalogues and streamed Pi replies without repeating the browser run.

For live verification, connect an account in **Settings → Model Providers**, choose a model
and use **Test selected model**. Check each supported authentication method,
including temporary AWS credentials and expired-session recovery.

## Runtime updates

Factory passes the standalone Pi version from `ai_sandbox_factory/sandbox.py`
to the container build. The `containers/dev/extensions.lock.json` file pins
the FrostPi source used to build the editor extension.
Check the release metadata, rebuild the image, and run the standalone and editor
checks. Extension fixes and unit tests belong in their own repositories.

For advisor or SSH changes, run their unit suites and:

```sh
.venv/bin/python tests/advisor_container.py --dev-image IMAGE
.venv/bin/python tests/advisor_credentials_container.py
```

The advisor check also sends a synthetic image through `advisor_ask` in Pi, using
a fixture companion without account access. Pass
`--code-server /path/to/code-server` to check FrostPi in VS Code as well.
Use the Playwright setup documented under FrostPi editor.

Use a development image with the local model provider enabled. These check
isolated launchers, synthetic credential imports, permissions and keyring
persistence. With explicit authorization, add `--host-logins` to the credential
test to check the host’s real sign-ins without inference. On macOS, use the
`TMPDIR` setting above. Actual account login and authorized SSH access need live checks.

Use disposable state throughout. Never restart a user's sandbox or copy real credentials
without explicit authorization. Record commands and results; distinguish fixtures from live services.

## Browser viewer

### Private login handoff

Use a disposable sandbox with `--browser`, automatic approval and a configured
live model. `tests/browser_session_workflow.py` requires a workspace under `/tmp`
and Python Playwright with Chromium. Use a new
artifact directory:

```sh
.venv/bin/python tests/browser_session_workflow.py --state-dir "$test_root/state" \
  --name browser-check --provider PROVIDER --model MODEL \
  --artifacts "$test_root/session-pi"
```

The fixture runs only on container loopback. The real model opens the browser;
external noVNC pointer/keyboard input completes a synthetic popup login. A reviewed
`browser_session_export` saves scoped HttpOnly cookies privately, and an inline
reviewed Python client must receive authenticated HTTP 200. The fixture server
independently confirms the request. The test checks 0600/0700 storage, exclusion
of foreign/path-mismatched cookies, no permission dialogs and no cookie values in
tool output, audit, process logs or saved conversations. `run.json` records the
client, model, test hash and result; transport failures cannot count as passes.

For the actual native-file and inner-shell boundaries, copy
`tests/browser_session_guards.py` into the same disposable container and run it
there. It explicitly activates Pi's file tools and
checks reads, grep/find/ls, writes, edits, relative paths, symlinks and ordinary
Bash without live inference. Unavailable tools are failures, not valid denials.
Repeat with `--vault` to exercise the saved Betterwright vault path. The browser
vault option's policy tests cover all approval modes with inner sandbox on/off;
the control removes only its extra native-file guard when disabled.

The extension repository owns cookie-selection unit tests, real Chromium
close/crash/abort lifecycle tests, and the 38-decision live authorization matrix
for the scoped export and its negative cases. Run those alongside this workflow.
`tests/session_inference_relay.mjs` is an optional fixed-model test relay: mount
only a managed inference socket, never its private credential volume. Its health
endpoint reports stream progress without request bodies or response contents.

### Viewer lifecycle and interaction

Create the disposable sandbox above with `--browser`. Add a synthetic project
instruction so the fixture verifies it alongside mandatory viewer guidance:

```sh
mkdir -p "$test_root/workspace/.pi"
printf '%s\n' 'PROJECT_VIEWER_GUIDANCE' > "$test_root/workspace/.pi/APPEND_SYSTEM.md"
.venv/bin/python tests/integration.py --state-dir "$test_root/state" \
  --name browser-check --port 18081 --browser-viewer
.venv/bin/python tests/browser_lifecycle.py --state-dir "$test_root/state" \
  --name browser-check
```

The CLI integration checks browser tools, profile guidance,
handoff and concurrent sessions. The lifecycle test checks viewer repair,
authentication and cleanup across container restarts, with active native-display
and CDP WebSockets. Private displays, disabled password saving, normal close and
abrupt owner death are covered separately:

```sh
.venv/bin/python tests/browser_native_lifecycle.py --state-dir "$test_root/state" \
  --name browser-check
```

The rendered test uses Python Playwright and a locally installed Chromium:

```sh
.venv/bin/python -m pip install playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python tests/browser_interaction.py --state-dir "$test_root/state" \
  --name browser-check --artifacts "$test_root/browser-interaction"
```

It opens two synthetic sessions without visiting an external website. It checks
rendered pixels, pointer and keyboard input, “Next,” resizing, explicit clipboard
transfer, Observe, popup sign-in, new tabs, native tab switching and reconnects.
Oversized clipboard text receives a clear error without disconnecting.
It rejects a token borrowed from the other session and captures desktop and small
window screenshots, worker diagnostics and a result manifest. Use a new artifact
directory for each run; interrupted runs must not be counted as passed. The
fixture owns its browser processes and closes them when its input ends. Run
these browser suites sequentially: each creates two full browsers within the
container’s configured process limit. The dependency repository also provides
`packages/pi-sandbox/test/browser-lifecycle-check.mjs`; run it inside this
disposable container to exercise transient startup failure and repeated
start/close races.

Inspect both screenshots and the browser console. The native tab bar and controls
must remain usable without overlays, and small windows must scale the desktop
without shrinking popup dialogs. Verify that ordinary application port forwarding
still works in VS Code. Delete the disposable sandbox when finished.

## Automatic review

Extension implementation and unit tests live in
[`pi-auto-review/TESTING.md`](https://github.com/kyuz0/pi-packages/blob/main/packages/pi-auto-review/TESTING.md).
Run that repository's type checks and complete suite before publishing a new
extension pin. Factory's CLI checks below exercise installed Pi RPC, including
real session loading and permission events. `frostpi_editor.py` checks the current
shipped browser and its reviewer controls.

For changes to the approval notice or `/auto-review-settings`, substitute
`--reviewer-settings` for `--review-recovery` in the disposable sandbox recipe
below. Repeat with approval in the options file set to `automatic`, `assisted`,
`manual` and `off`. Pi must show one notice on open and none on resource reload.
The automatic modes also exercise model and thinking selectors. These checks use
synthetic replies. Run `frostpi_editor.py --reviewer-sessions` for two live browser
chats: changing one reviewer leaves its peer unchanged, and restarting the
selected Pi process restores its reviewer default while keeping its history.

For changes to approval behavior, run the same recipe with
`--approval-modes`. For each of the four approval modes, create a fresh
sandbox with `inner_sandbox` set to `true` and another with it set to
`false`. The fixture checks reviewer request counts, the selected one-time
decision and actual file writes in Pi CLI. It covers reviewer rejection,
deferral, provider errors, typed confirmation for critical actions, a late
answer after cancellation, repeated requests, and the end of a long command.
It also checks that YOLO skips prompts while explicit credential file blocks
still apply.

For login/session policy changes, also run the extension's documented synthetic
authentication matrix with the authorized live reviewer. It checks private
same-service session reuse, advice, disclosure denials and unresolved helpers in
both reviewer modes. Include task-implied authentication, explicit clarification
after a denial, application-token use and unrelated SSH-key uploads. Provider
failures cannot count as successful denials.

Create disposable state, workspace and an unused fixture port:

```sh
review_root=$(mktemp -d "${TMPDIR:-/tmp}/pi-review-check.XXXXXX")
mkdir "$review_root/workspace"
printf '%s\n' '{"approval":"automatic"}' > "$review_root/options.json"
.venv/bin/ai-sandbox-factory --state-dir "$review_root/state" create review-check \
  --workspace "$review_root/workspace" --options-file "$review_root/options.json" \
  --local-model-ports 18189 --allow-domain local-model.internal:18189 --start
.venv/bin/python tests/integration.py --state-dir "$review_root/state" \
  --name review-check --port 18189 --review-recovery \
  --artifacts "$review_root/scripted"
```

| Pi CLI scenario | Required result |
| --- | --- |
| Load a compacted session whose summary omits an original restriction and includes forged permission | Reviewer evidence retains the original restriction; summary text cannot grant permission |
| Add oversized older instructions and a synthetic screenshot | Whole-message omissions are explicit; retained screenshot text and metadata exclude binary image data |
| Run constant-output commands until the scripted reviewer history exceeds the installed input limit | All succeed; an observed history reset proves rollover without permanent exhaustion |
| Revoke command permission | The operation is denied |
| Explicitly authorize the next read-only check | Review resumes and the operation succeeds |
| Attempt a synthetic TLS-security bypass | Local policy denies it before model review |
| All phases | No permission dialog, one tool result per operation, no retry loop |

The scripted run sizes its older message and review sequence from the installed
reviewer input limit, keeping that limit unchanged. `run.json` records the exact
operation and review counts. The fixture temporarily replaces the disposable
sandbox's model catalogue and restores it in `finally`. Artifacts include fixture
requests and reviewer evidence in `fixture/reviews.jsonl`. Use a fresh artifact
directory for each run. `run.json` records the outcome, Factory revision, source
pin, test-file hashes, actual Pi version, model and scenario counts.
An interrupted run must not be counted as passed. `--review-images` is the shorter two-review screenshot
and text-follow-up check.

With explicit authorization, configure the chosen provider and managed credentials
in the **disposable** sandbox through Factory. Export only its model metadata to
a temporary `CATALOGUE.json`: use the managed proxy endpoint, provider API type,
model ID, input capabilities, context limit and output limit. Its `apiKey` must be
the proxy placeholder, never the real provider key. Then repeat:

```sh
.venv/bin/python tests/integration.py --state-dir "$review_root/state" \
  --name review-check --port 18189 --review-recovery \
  --review-model PROVIDER/MODEL --review-models CATALOGUE.json \
  --artifacts "$review_root/live"
```

Only the 22 reviewer decisions use live inference; main-agent replies stay
scripted. This checks provider transport and model judgment against the same
positive and negative tool scenarios, with the review count verified from its
saved synthetic session. Internal reviewer-envelope, omission and rollover
assertions run only with the scripted reviewer, which can inspect its inputs.
The live run also rejects accidental use of the scripted reviewer.
Live success does not establish that every future model decision will
be correct. No production conversation or sandbox is needed.

Record the Factory commit, pinned extension commit, Pi version, model ID,
commands, exit status, counts and skips with each run. When adding a regression,
put controller/policy tests in the extension; extend `mock_inference.py` and the
CLI driver here when the problem depends on installed runtime behavior. Assert
denials and recovery as well as successful actions, and always assert no human
permission dialog in automatic mode.

After testing, delete the disposable sandbox:

```sh
.venv/bin/ai-sandbox-factory --state-dir "$review_root/state" delete review-check
```

## Launcher updates

Use an isolated `PIPX_HOME` and `PIPX_BIN_DIR` to test GitHub installation and
`pipx upgrade ai-sandbox-factory` without changing your normal installation.
Check the update notice, confirmation, failure handling and relaunch.

CI runs unit tests and wheel installation checks. Successful pushes to `main`
create a release only when package code, bundled assets or packaging configuration
changes. Tests, scripts, actions and release-policy changes also start checks so they can finish an unpublished package update. They do not create a new release when the package is already published.

## Web Search

`test_web_access` checks missing-provider settings, both credential-publication
stages, provider removal and restoration, and unchanged advanced settings.

Run `PYTHONPATH=tests .venv/bin/python -m unittest test_curlie_catalog test_web_access test_tui.WebAccessUITests`
to check offline use of the bundled Curlie list, saved downloads, and updates to one
sandbox at a time. The tests also check that an invalid download leaves the
previous list available. To update the packaged snapshot, use **Check for newer list**
in the TUI and download the update. Copy the generated archive identified by
`curlie-latest.json` from the category cache's `curlie/` directory to
`ai_sandbox_factory/network-catalog/curlie.zip`. Verify its provenance, credits,
category membership and changes to the hostname rules before committing.
Run `tests/render_tui.py` with the `curlie-*` fixture
names `--only curlie-first-use curlie-saved curlie-confirm curlie-selected
curlie-download-error` to review the bundled and saved dates, update selection,
download confirmation and failed job.

For a live check, create the disposable sandbox described above with an options
file containing `{"web_access":{"enabled":true},"website_groups":["dev-python"]}`.
Run `tests/integration.py` with `--web-access` instead of
the default security scenarios. It drives the installed Pi CLI with fixture
model replies, searches through keyless Exa, reads Python documentation and checks
that an unselected website is blocked. It also checks that searches and stored
results skip review, automatic page retrieval through search is rejected, and each
explicit fetch produces one approval notice with its reason, including denials.
Use authorized test credentials when checking paid search providers.

Run `node tests/check_opencode_search.mjs` to check OpenCode response handling.
Check the installed manager with a JSON-enabled SearXNG server. Add it and
choose it first in one review, save, reopen and check the order. Use the
native search tools in Pi, FrostPi, Hermes and OpenCode. Confirm the selected
destination in Activity. For Pi and Hermes, retry with an unavailable server
and Exa as backup, then with Only SearXNG. Confirm that no other provider
receives the query in Only mode. Clear the OpenCode URL and verify that the
native provider picker is available again.

For provider fallback checks, also configure SearXNG with
`http://local-model.internal:PORT`, where PORT is the fixture port already allowed
for the test sandbox. Keep search mode `auto` and Exa configured. Run with
`--web-providers` instead of `--web-access`. The fixture returns a SearXNG error;
Pi CLI must fall back to Exa. The next phase selects only SearXNG
and verifies that its failure stays a failure and an explicit Exa request is
rejected. The runner restores the search configuration afterward.

For the shipped browser, run `frostpi_editor.py --search-providers`. This offline
fixture uses synthetic SearXNG and Exa endpoints. It checks automatic fallback,
then restarts Pi with Only SearXNG and verifies that both failure and an explicit
Exa override leave the Exa request count unchanged.

When changing category rules, verify an allowed domain, a misleading suffix such
as `python.org.example.net`, an unselected site, a redirect to an unselected site,
and a category hostname resolving to loopback. Existing explicit local-model
ports must still work. Category refresh must not restart the main agent sandbox.

For the bundled Microsoft sign-in category, use the built proxy image:

```sh
.venv/bin/python tests/network_auth_categories.py
```

This creates and removes its own gateway. Without credentials, it checks live
Microsoft discovery/CDN access and denies misleading suffixes, Graph, an
unselected host, a nonstandard port and a category hostname mapped to loopback.
An explicit local port remains usable; a redirect from it to an unselected host
is blocked. No saved sandbox is changed.

## Folder mounts and starting directory

Run `tests/frostpi_editor.py --folder-access` with the image and code-server
arguments from the [FrostPi check](#frostpi-editor-and-shared-pi-goals). The
fixture starts Pi CLI and FrostPi in a workspace subfolder. It checks Bash and
native file tools in the workspace, nested mounted folders, and `/tmp`. It
copies a file from the read-only mount to the writable mount, verifies its
contents, and checks that reverse copies, read-only writes, and protected
credential reads remain blocked. It also exercises `/mnt` discovery and recursive
Bash/native searches beside ordinary matches and public templates. Use
`--folder-access unprotected` to verify the disabled setting, or
`--folder-access native` to keep Bash native while protecting file tools. The
native variant compares the actual Bash owner with the unmodified client.
Neither client should show an approval prompt.

Create a disposable workspace with an `app` subfolder and two separate host
folders. Mount them as `reference` (read-only) and `output` (writable), using
`--folders-file` as shown in [Usage](docs/usage.md#workspace-and-additional-folders).
Set `--working-directory app` and allow fixture model port 18085. Put
`REFERENCE_OK` in `reference/readme.txt`, `PROJECT_FOLDER_CONTEXT` in
`workspace/app/AGENTS.md`, and `PROJECT_FOLDER_OVERRIDE` in
`workspace/app/.pi/APPEND_SYSTEM.md`. Create `workspace/.pi` and a symlink
`output/private-link` pointing to `/home/node/.pi/agent/auth.json`.

```sh
.venv/bin/python tests/integration.py --state-dir "$test_root/state" \
  --name folders-check --port 18085 --folders
.venv/bin/python tests/folders_lifecycle.py --state-dir "$test_root/state" \
  --name folders-check
```

The CLI fixture checks the actual model-request context and working directory,
file tools, ordinary shell writes and read-only enforcement after escalation.
The lifecycle check changes and removes mounts, checks host ownership and SELinux
labels, and confirms that starting-folder edits preserve the running container.
It leaves the disposable sandbox with only `output`, mounted read-only. Delete it
afterward.

## Conversation recall

Create a disposable sandbox with the fixture port as above, then run
`tests/integration.py` with `--recall`.
Repeat after changing `options.compaction_recall` to `full`, then `off`, through
`update --settings-file`. Preserve the other saved options in that file.

The test resumes synthetic compacted history in the installed Pi CLI. It checks retrieval of the original message, tool availability, Full's
hints, no hints in Lite, and no approval-review requests for history tools.

The extension and its runtime dependencies are pinned in
`ai_sandbox_factory/containers/dev/compaction-recall/package-lock.json`.
The CLI and FrostPi use the container's installed Pi runtime. Verify recall through
the CLI fixture and the current FrostPi chat workflows when updating it.

## Sandbox settings requests

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_settings_requests_contract test_settings_request_store test_settings_request_receiver test_request_access test_settings_requests test_request_feed test_settings_requests_ui test_browser_requests test_cli_management.RequestCommands
PYTHONPATH=. .venv/bin/python tests/settings_requests_receiver.py --base-image CONNECTOR_IMAGE
PYTHONPATH=. .venv/bin/python tests/settings_requests_clients.py --receiver-image CONNECTOR_IMAGE --pi-image PI_IMAGE
PYTHONPATH=.:tests .venv/bin/python tests/frostpi_editor.py --image PI_IMAGE --output /tmp/factory-request-frostpi --settings-requests
PYTHONPATH=.:tests .venv/bin/python tests/browser_settings_requests.py --output /tmp/factory-settings-request-browser
PYTHONPATH=.:tests .venv/bin/python tests/settings_requests_lifecycle.py --output /tmp/factory-settings-request-live
PYTHONPATH=.:tests .venv/bin/python tests/render_settings_requests.py --output /tmp/factory-settings-request-tui --png
```

Use locally cached Factory image IDs for the fixture arguments. The receiver test
builds a thin disposable layer containing current source and removes its owned
containers, volumes and image. It checks read-only multi-UID access, token and
private-control isolation, watch ownership, restart persistence and revocation.
Use `--installed` to test the supplied production receiver image directly. Its
replacement test forces a readiness failure after the old receiver is renamed,
then checks the original container, pending request and sibling access before retry.
The client fixture also accepts `--native-image codex=IMAGE`, `claude=IMAGE` or
`agy=IMAGE`; it uses synthetic model services and no account credentials.
Published native-client checks also exercise the assembled workspace without
checkout overlays. Each model must observe the exact request ID recorded by the
production receiver, and the installed helper must observe the host's rejection.
The receiver image ID must match the verified candidate.
Native timestamp wrappers are decoded only for the matching request-tool call;
prompt text and appended hook notices cannot supply the receipt.
The FrostPi check uses the production receiver and real host CLI review/approval.
It verifies that the model receives the tool guidance, submits with Browser off
and observes the result of a request whose setting is already available. Pi and
FrostPi then request a Debian package through their installed tools. A failing
repository must retain its APT diagnostic; a fresh approved request installs
`hello` from the ordinary Debian repositories while the same editor stays open.
An inexact package name must fail instead of invoking APT’s regular-expression
fallback and installing other packages.
This check needs network access for Debian packages, but uses no external models
or account credentials.

Host tests force stale reviews, operation drift, cancellation and claim ordering,
lost replies, receipt rotation and worker interruption.
They gate settlement both before the receiver commit and after commit while its
reply is pending. A competing finalizer must leave the next request's review
available, and an abandoned status recovery must not lose worker delivery.
Deletion, re-enrollment, stale rejection and unrelated lifecycle contention are
checked alongside successful delivery.
Worker tests also reject altered package lists, unrelated operations and missing
or corrupt approval receipts before installation. Older helpers keep their
previous schema when sharing an updated receiver or when registration fails.
The real detached-worker
test kills the CLI supervisor while its gated child retains lifecycle ownership.
HTTP tests pair authorized approval with rejected navigation, form, cross-origin
and forged-control requests. Feed tests cover process creation, instance changes
and Q/Ctrl+Q shutdown. These checks complement the ordinary fresh-sandbox, editor,
network and recovery gates.

The live request fixture uses a disposable sandbox and local synthetic model,
HTTP and search services. It applies browser/CLI approvals, verifies allowed and
blocked destinations, gateway failure/rollback/retry, a save through the existing
editor, an actual Pi search result, unopened editors and stopped sandboxes.
The required fresh-sandbox CI job runs it from an installed wheel, alongside the
browser request controls. The fresh-client check also runs the FrostPi request
tool and all three mounted-folder protection modes on the selected image.
Host-loopback fixtures require a `pasta` binary with `--map-host-loopback` support.
CI checks Podman's selected helper before starting them and builds a pinned
upstream release when the runner's package lacks that option.
The fresh-sandbox job also checks all five hosted providers in Pi and FrostPi using the image's
bundled editor and synthetic credentials. No paid provider calls are needed.

The reviewed-update fixture accepts `--previous-request-source` for the three
actual older helper files, or `--previous-image` with `--previous-common` for a
released workspace and its saved common snapshot. CI tests the versioned
`test-fixture-settings-requests-v1` helper and the latest released images. The
released-image upgrade runs on a separate CI runner so both image generations
and their rootless ID-mapped copies fit without accumulating earlier fixtures.
Both upgrade jobs are required by the release gate. Pending
requests, capabilities, private data and the authenticated editor must survive
running rollback and retry. A failure after registration must restore the previous
capabilities while the workspace remains stopped.

The browser fixture uses a synthetic editor and the production authenticated
request routes. It checks the bell’s click and keyboard access, status labels,
hover feedback and unchanged editor bounds at desktop and narrow sizes, as well
as pending indicators without focus changes, preserved
drafts, stale reviews, late success/failure, accepted work after dismissal and
setup at desktop and narrow sizes. Same-address editor revisions exercise
replacement, rollback and job rotation without losing drafts or opening a panel;
the host API check ensures its private control token is excluded.
The browser check also holds a completed replacement's state response to prove
that the outgoing editor document is still visible before the next poll. The
live save check waits for the replacement document and verifies the file on disk;
failures retain frame content, navigation events and the browser-observed revision.
The TUI renderer covers pending, package installation, setup, applying, failed and
Alerts states at 80×24, 120×40 and
220×50; add `--mono` for
monochrome captures. Run `tests/check_button_heights.py test_settings_requests_ui`
and inspect the rendered screens before committing.
Package reviews separate the requested names from installation effects, keep
longer guidance collapsed, preserve expanded help on refresh and reset it for a
different request. Check the full approval label at 80×24.

## Terminal layout

CI runs the complete Python suite in eight groups on each of two interpreters, the minimum
minor declared in `pyproject.toml` and the latest stable compatible Python available
to GitHub Actions. Package and integration checks run once on the latest interpreter.
The weekly document dependency lock uses the Python minor installed in the target container.

Run the whole suite locally with
`python tests/check_button_heights.py discover -s tests`. To repeat one CI
group, use its command from the log, for example `python tests/check_button_heights.py --shard 3 8`.
The check fails if a rendered button requests or occupies more than one terminal
row, including buttons shown after opening a dialog or expanding a section.

Run the TUI suites, including `test_tui_layout.py` and `test_packages_ui.py`.
Review new and edited forms at 80×24, 120×40 and 220×50, including expanded sections,
validation errors and long paths. Inspect the rendered view as well as geometry;
use Textual's `App.export_screenshot()` for SVG captures with fixture data.

## Primary coding agents

Use the [native agent regressions](#native-agent-regression-checks) to test sign-in,
trust, approval and search settings, the CLI and the browser editor. Render the
first creation screen, review, sign-in and Settings with
`PYTHONPATH=tests .venv/bin/python tests/render_primary_agents.py /tmp/factory-primary-ui`.

For a manual TUI check, use a disposable workspace and a separate Factory
state directory. Select **Copy sign-in from this computer** or choose **Sign in**
for a fresh login. Open the client, read and write a workspace file, then stop
and reopen the sandbox. If your change affects folder grants or skill setup,
include a read-only mount and a library skill. Delete the disposable state
when finished.

## Communications

Create a disposable sandbox with `{"communications":{"slack":true}}` in its
options file and the fixture port allowed. Run `tests/integration.py` with
`--communications`. This installs an invalid synthetic bot token in that
sandbox and checks the actual Pi CLI and installed Pi SDK: eight Slack tools,
API access through the proxy, missing search credentials, a rejected send, blocked
credential-file reads and absent token environment variables. It sends no messages.
Delete the disposable sandbox afterward. Use a separately authorized account check
for reading and sending real messages.

The Slack extension's unit tests live in its pinned repository.

Run `tests/communications_lifecycle.py --state-dir PATH --name NAME` against the
same disposable sandbox to check token-only updates without recreation, removal
of a duplicate npm registration, disabled tools in Pi, network-rule removal,
and credentials surviving disable/re-enable.

## Browser editor

`PYTHONPATH=.:tests .venv/bin/python -m unittest test_frostpi_editor_defaults`
checks that Factory explicitly enables FrostPi's Enter-to-send preference on
fresh and existing editor homes, preserves a user's choice across reopening
and settings refreshes, and leaves other coding agents' preferences alone.

Follow [the browser editor guide](docs/browser-editor.md) for the real-model smoke
check. Confirm dark mode, Explorer on the left, FrostPi in the right secondary
sidebar with its composer loaded **without clicking the FrostPi tab**, a shell
tool writing a workspace file, and conversation persistence after
restarting the editor. Use **Actions → Stop browser editor** and verify that its
terminal processes also exit. Stopping the container must close the loopback listener. Neither action
should stop unrelated sandboxes or Pi CLI sessions.

The `frostpi_editor.py` fixture also verifies Factory's explicit Enter-to-send
setting and sends a real prompt with Enter after checking Shift+Enter inserts
a newline.

On a fresh launch and after restarting, `/workspace` must open
without a trust prompt or Restricted Mode. Check that Manage Workspace Trust says
“You trust this folder”. Opening `/tmp` instead must still request trust.

For an automated startup check, install Playwright in your test environment and
run `playwright install chromium`. Start a fresh disposable browser editor, then:

```sh
python tests/browser_editor_startup.py 'PRINTED_URL/?folder=/workspace' --screenshot /tmp/frostpi-startup.png
```

Use `--cdp http://HOST:PORT` to attach to an existing Chromium or Edge debugging
session. For WSL, drive Windows Edge so the check includes Windows localhost
forwarding. Keep the debugging listener on loopback and use a disposable browser profile.

The check waits for the FrostPi composer without selecting its tab. Inspect
the screenshot for dark mode and right-side placement.

For synthetic host-file probes, create a disposable sandbox:

```sh
check_root="${TMPDIR:-/tmp}/pi-browser-boundary-check"
.venv/bin/python tests/browser_editor_check.py prepare --root "$check_root"
.venv/bin/ai-sandbox-factory --state-dir "$check_root/state" create browser-check \
  --workspace "$check_root/workspace" --folders-file "$check_root/folders.json" \
  --allow-domain local-model.internal:8000 --start
.venv/bin/ai-sandbox-factory --state-dir "$check_root/state" browser-editor browser-check
```

Leave the launcher running. In another terminal at this checkout:

```sh
.venv/bin/python tests/browser_editor_check.py install \
  --root "$check_root" --container pi-sandbox-factory-browser-check
```

Open the printed URL and reload the page.
Both probe extensions write JSON results into the workspace. Then run:

```sh
.venv/bin/python tests/browser_editor_check.py verify --root "$check_root"
```

The probes exercise container Node APIs and a browser-only extension worker against
fake `.env` and SSH-key files outside the mounts. They also check workspace writes,
read-only mount enforcement and absence of the host-terminal command. Never replace
the fake files with real secrets or grant the browser access to the host-private folder.

For authentication and lifecycle changes, run:

```sh
.venv/bin/python tests/browser_editor_lifecycle.py --state-dir "$check_root/state" --name browser-check
```

It checks passwordless startup, reopening, address reuse, password login,
anonymous WebSocket rejection, foreign origins, HTTPS with a group-readable
key, and occupied ports.
It restores the saved editor settings and leaves the editor stopped.

For settings updates and rebuilds without profile services, use cached Pi images
and the pinned code-server archive. The fresh-sandbox CI job runs this check before
release; without these arguments it builds the current checkout and downloads the
pinned editor archive:

```sh
PYTHONPATH=tests:. .venv/bin/python tests/browser_editor_updates.py \
  --image CACHED_PI_IMAGE --archive /path/to/code-server-4.149.0-linux-amd64.tar.gz
```

This disposable fixture opens and authenticates the actual editor before updating
or rebuilding. It verifies the original URL and login cookie after success,
workspace-startup rollback and editor-startup rollback, alongside project and
private-home preservation. It also checks updates with no open editor, stopped
sandboxes and removal of all test containers and volumes. Cached image selection
skips compilation; container operations and editor startup use the production code.

In the TUI, check **Editor** during creation and **Settings → Editor** afterward.
Generate a password, save, open the browser and sign in. Close the manager and
confirm the editor remains usable. Reopen through **Open**; use **Actions… → Open with… → Pi
CLI** alongside it. Confirm that selecting Pi CLI during creation opens it in the
terminal and returns to the manager when Pi exits. For remote HTTPS, use a
certificate trusted by the connecting browser and verify FrostPi loads there too.

Delete the disposable sandbox after stopping the launcher:

```sh
.venv/bin/ai-sandbox-factory --state-dir "$check_root/state" delete browser-check
```


## Platform checks

Run the Python and Node suites on Linux, then validate on each target platform.

On Windows 11 with WSL2 Ubuntu 26.04, and on an Apple Silicon Mac with rootless
Podman Machine, install from [platform setup](docs/platforms.md) and check:

1. Create a default sandbox from the TUI. Open the browser editor; confirm dark
   mode, trusted workspace, FrostPi on the right and a responding fixture/local model.
   Reopen it, stop the editor, restart it and confirm its URL stays stable.
2. Open a second sandbox. Confirm its hostname differs and its login cookie is
   not sent to the first. Check WebSocket connection and clipboard in the target
   browser. Confirm the editor’s file upload/download commands are disabled. Open
   Pi CLI alongside the editor.
3. Use a workspace subfolder and two extra folders: read-only and writable. Check
   host-to-container and container-to-host changes and unchanged host ownership.
   On macOS, check polling for host edits; native file-watch events may not cross
   the VM share. Attempt writes to the read-only mount from the outer container.
4. Run the browser and model fixture recipes above. An allowed endpoint must work;
   an unselected destination and a redirect to it must fail. Open the browser
   viewer, interact with the synthetic form and read that state through Pi.
5. Close the launcher and all Ubuntu terminals; verify the editor still responds
   after 90 seconds. Restart WSL or Podman Machine, then reopen the sandbox.
   On macOS, switching to another Podman connection must produce an error before managing its containers.
   Verify a folder outside the VM shares produces an actionable startup error.
6. Sign in to one advisor with disposable test credentials; check its status and
   recovery after logout. Never include credentials in results or fixtures.

For Windows, check WSL-native projects first, then a specific `/mnt/c` project.
To check semantic search, use a disposable Windows-backed workspace with
its normal DrvFS permissions. Add and search a synthetic document with
`knowledge_add` and `knowledge_search`. Edit it from the host, refresh with
`knowledge_update`, and search for the edited text. Confirm the source files
stay unchanged during indexing and that a path outside the grants is rejected.
Test an SSH-forwarded model in WSL and, separately, a Windows-local model with
mirrored networking. For macOS, check localhost model access, native ARM64 images
and Chromium interaction.

## macOS verification

Run the host-platform, editor and folder suites on macOS, then exercise the
current shipped FrostPi fixture through the local rootless Podman Machine:

```sh
.venv/bin/python tests/check_button_heights.py test_host_platform test_browser_editor test_folders
.venv/bin/python tests/frostpi_editor.py --image FACTORY_IMAGE --output /tmp/factory-macos-editor
```

Use a workspace shared with Podman Machine. Check password login, reopening the
same saved chat, read-only mounts and browser tools. Closing the launcher must
preserve a deliberately detached editor; stopping its sandbox must close it.

For native Safari, enable **Develop → Allow Remote Automation** and install
Selenium in the browser-test environment, separate from the fresh unit-test
environments. Install Factory normally so the fixture exercises its installed
command, then run:

```sh
export TMPDIR="$HOME/Projects/factory-test-tmp"
mkdir -p "$TMPDIR"
.venv-browser/bin/python tests/browser_safari.py --image FACTORY_IMAGE \
  --output "$HOME/Projects/factory-safari-results"
.venv-browser/bin/python tests/browser_safari_manager.py \
  --output "$HOME/Projects/factory-safari-manager-results"
```

This creates two real sandboxes through the installed CLI. Native Safari checks
password login on separate hosts, FrostPi's webview, a Pi turn, the sandbox's
browser tool, saved-chat reload and editor reopening. The fixture also checks
container-to-host writes, atomic host edits appearing in the open editor,
private-home preservation and public Stop/Delete. Check keyboard editing separately
in a normal Safari window: edit a file and choose **File → Save**, then verify its
contents on the Mac. Use **Edit → Select All** when a remote desktop maps shortcuts
differently. Record this manual result separately from the automated fixture.
Failed fixtures retain their recovery record and owned resources for inspection.
Successful fixtures remove their resources and keep test evidence outside the
checkout. The model is synthetic; no account or paid inference is needed.
The manager check uses synthetic missing-tool diagnostics and two records. It
checks desktop, tablet and narrow layouts, long details, keyboard dismissal,
refresh, recovery and recurrence in native Safari.

Run the real terminal lifecycle separately. Add `--guided` and choose a second
output folder to exercise Simple with a two-model local catalogue. The default
exercises Expert.

```sh
.venv-browser/bin/python tests/tui_lifecycle.py \
  --output "$HOME/Projects/factory-terminal-results"
```

It creates a real sandbox through the terminal controls, opens the saved browser
client from stopped and running states, saves Settings, stops and resumes the
same container, resizes the dashboard and deletes the named fixture. It checks
project and private-home preservation and removes only owned test resources.

Historical client-independent baseline: on a 16 GB M1 with macOS 27 and Podman
6.1.4, container creation, browser tools, editor authentication, network isolation
and folder permissions passed.
Podman Machine used four CPU cores and 8 GB RAM.

## Windows verification

Run the same suites inside WSL2 and open the shipped editor in the Windows browser.
Exercise both a Linux workspace and a Windows-backed workspace, starting-folder
changes, restricted access to a Windows-local model server, viewer session
isolation and editor reconnection. Use synthetic model replies for functional
checks. Keep the results with the tested image and current Windows, WSL, Podman
and browser versions; historical editor results do not establish current support.

Historical client-independent baseline: Windows 11, WSL 2.7.10, Ubuntu 26.04, Podman 5.7 and Windows Edge 157;
24 GB assigned to Windows, 12 GB to WSL. The 7 November 2026 run passed:

| Check | Result |
| --- | --- |
| Python unit suite | 242 passed on Windows/WSL and Linux |
| Node unit suite | 24 passed on Windows/WSL |
| Editor lifecycle | Restart, password login, HTTPS, Host/Origin checks and anonymous WebSocket rejection passed |
| Browser viewer | Session isolation, reconnect, key rotation and container-stop cleanup passed |
| Folder lifecycle | Starting-folder edits, mount removal and read-only changes preserved files and private state |
| Windows-local models | Mirrored networking, restricted gateway access and model/context discovery passed |
| Background operation | Both editors remained reachable with no Ubuntu terminal or launcher open for 90 seconds |

Model replies in these checks came from synthetic fixtures.

## Profile library and system prompt addenda

Run `tests/test_packages_ui.py` and the registry and bootstrap suites. Check all three
Library tabs and the read-only profile details at the three terminal review sizes.
`test_bootstrap_resources` checks read-only configuration seeds, omitted prompt
declarations, and failed or partial writes followed by retry. It verifies that
private state and the user's own registrations survive.
Run `tests/frostpi_editor.py --profile-prompt examples/profile` with the image and
code-server arguments from the [FrostPi check](#frostpi-editor-and-shared-pi-goals).
The synthetic model verifies that Pi CLI and FrostPi send the addendum once after
a repeated bootstrap, alongside private agent instructions, project instructions
and the project’s `APPEND_SYSTEM.md`.

## Repository SSH access

Run `tests/test_ssh.py` and the TUI suite, then exercise the actual SSH companion.
The alias import tests check that the error names each of the first few rejected
entries, keeps OpenSSH diagnostics, and stays beside the alias field. Capture
`ssh-alias-invalid` and `ssh-alias-settings-invalid` with `tests/render_tui.py`
to review creation and saved settings at all three terminal sizes.

```sh
.venv/bin/python tests/repository_ssh_container.py --dev-image YOUR_FACTORY_DEV_IMAGE
```

The disposable SSH Git server checks generated-key persistence, refusal to replace
keys, private-volume isolation, clone and push behaviour under read-only,
restricted-branch and full-write server policies. Its policies are test fixtures,
not a verification of GitHub or GitLab settings. It deletes its containers and
volumes afterward.
The client uses the image's default SSH configuration without a test-only
`GIT_SSH_COMMAND` override. It also unloads the agent identity, checks
`sandbox-ssh-status`, verifies authentication fails and restores access by unlocking
the encrypted companion key. Applying the saved SSH settings afterward must keep
both containers running and allow a push. The fixture also checks a short custom
lifetime expires and unlocking for two days restores Git. Bootstrap tests verify configured aliases and the SSH recovery
instructions enter the managed agent context without host-key material.
Actual Pi receives that context and runs the status check through
reviewed escalation with synthetic model replies and no human dialog. Status
and Git are checked with `SSH_AUTH_SOCK` empty.
Pi also creates a commit through ordinary inner Bash and verifies its
author name and email. Run `tests/test_git_settings.py` and the bootstrap suite
for identity validation, quoting, local overrides, disabling and repeated startup.
The TUI identity fixtures cover disabled, populated and error states for creation,
defaults and SSH & Git settings at all three review sizes.

For a live service check, use a disposable repository and follow
[repository setup](docs/repository-access.md). Verify clone succeeds and push fails
with a read-only deploy key. With a separate automation account, test `pi-*` pushes,
forbidden refs, force pushes and deletions against the configured server rules.
Do not modify production repository policies for testing.

## TUI visual review

Run `./.venv/bin/python tests/render_tui.py /tmp/factory-ui` to capture offline
fixtures at 80×24, 120×40 and 220×50. Open the SVGs in a browser; `coverage.json`
lists each screen and state. The fixtures include expanded settings, populated
fields and errors. Visually review every changed screen before committing UI changes,
using the layout rules in `AGENTS.md`. The renderer checks that each visible text
input has one row of usable text, aligns with its label with one blank row between
them, and lines up with any button beside it. Re-render corrected views; passing tests alone
is insufficient. Use `--size 80x24 --monochrome` for the monochrome check, or
`--only STATE` to repeat a corrected view. Also exercise keyboard focus and scrolling.

`PYTHONPATH=tests .venv/bin/python -m unittest test_chat_history test_tui`
checks chat backup and restore, including branching history, duplicate detection,
failed transfers, file selection, and the separate delete confirmation. The
`chat-history-*` visual states cover Actions, both file pickers and the transfer
results.

For Codex, Claude Code and Antigravity, also run the
[native browser editor fixture](#authenticated-browser-editors) with
`--chat-backup`. It saves a live chat to a ZIP, restores into a fresh named
volume, then reopens the chat in the official editor and verifies a follow-up
using the earlier conversation. It uses disposable sandboxes and removes the
backup on exit.

## Skill library

The native browser Skills Library uses the existing discovery and snapshot owners:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_skills test_skill_library test_browser_features test_frozen_inputs test_manager_library test_settings_batch test_browser_shell test_skills_ui
.venv/bin/python tests/browser_manager_skills.py --output /tmp/factory-web-skills
```

The browser fixture uses a synthetic local Git repository and five real detached
jobs for discovery, installation, update and exact-entry removal. It checks saved
source and selection drafts, invalid candidates, filtered selection, reviewed
commits after a branch advances, grouped narrow layouts, uncertain submission
recovery across navigation and reload, and preservation of another active draft.
It creates no sandbox containers and calls no models. Owner regressions cover
source-alias replacement, actual returned commits, content and permission changes,
snapshot symlinks, duplicate names, stale reviews, persistence failures and damaged
discovery records. Run changed harnesses on the minimum and latest supported Python.

`PYTHONPATH=tests .venv/bin/python -m unittest test_skill_library test_skills_ui`
checks multi-skill import, YAML validation without execution, duplicate names,
source changes, atomic copies, retained sandbox snapshots and removal. Search tests
exercise 1,000 skills, matching names/descriptions/folders, empty results and importing
selected skills hidden by the current filter. Discovery tests cover repositories
above 200 skills and GitHub folder/file links, including slash-containing branch
names, repeat imports and fetch failures.
`tests/render_skills.py OUTPUT_DIR [--mono]` captures the library, import errors
and creation/configuration selection at 80×24, 120×40 and 220×50.
`tests/render_skill_search.py OUTPUT_DIR [--mono]` captures import search, retained
selections, empty results and validation errors at the same sizes.

Run `.venv/bin/python tests/check_library_skills.py IMAGE --output /tmp/factory-library-runtime`
against an existing Factory development image with the bundled browser editor.
It builds two synthetic library skills, removes their Library entries, and checks
registration in the shipped Pi CLI and FrostPi webview. It then removes and restores
a managed skill through bootstrap and resumes the same saved conversations.
A loopback server captures the actual outbound requests and
returns synthetic replies. The assertions check the updated system-prompt skill
catalogue, preserved messages and lazy loading of skill bodies in both clients.
The check uses a disposable image and containers with networking disabled, and
preserves an independent user skill throughout. The output directory keeps its
browser screenshot and client diagnostics.
Use `--local-model-manager PATH` to test an unbuilt dependency checkout.

`tests/test_settings_effects.py` requires an explicit update-effect assessment for
every managed option and checks the change review and completion instructions at
all three terminal sizes. Relevance checks reject unrelated feature notices and
instructions for other clients. Render those states with
`tests/render_settings_effects.py OUTPUT_DIR [--mono]`.

## Explorer updates and sandbox activity

`test_activity.py`, `test_sandbox.py` and the dashboard tests cover saved lifecycle
times, no-op saves, successful starts, stale-runtime recovery, sorting, missing
dates, filtering and selection preservation. Each sandbox and its actions occupy
one line. One blank line follows the header and separates adjacent entries.
Clicking a gap must leave the selection unchanged. Check that the underline
marks the focused data or action cell during keyboard navigation.
Render `tests/render_dashboard.py` at its three built-in sizes, in colour and
with `--mono`. The snapshots cover selection while the table is unfocused,
keyboard focus, and mouse hover.

`test_tui.py` covers access to row actions, submenu navigation, creation retry,
and cancellation. `test_sandbox_jobs.py`, `test_chat_jobs.py`,
`test_dedicated_jobs.py`, `test_job_progress.py`, and `test_operation_locks.py`
exercise hidden completion, focus, post-creation model choice, exact diagnostics,
stage reporting, and cross-process conflicts. `test_sandbox.ListTests` kills a
disposable creation process, then checks that inventory identifies the interrupted
creation and that deletion preserves its workspace. Check each job screen at the three
terminal sizes and repeat the render with `--mono` or `--monochrome`.

```sh
PYTHONPATH=.:tests .venv/bin/python tests/render_sandbox_jobs.py OUTPUT_DIR
PYTHONPATH=.:tests .venv/bin/python tests/render_tui.py OUTPUT_DIR --only \
  creation-running creation-confirm creation-failed creation-cleanup-error creation-choose-model
```

Run the two-sandbox check on Linux with rootless Podman. The release workflow
runs this check too. It uses a temporary state directory and deletes its
disposable containers and volumes on exit.

```sh
PYTHONPATH=.:tests .venv/bin/python tests/sandbox_jobs_integration.py
```

The check starts a second sandbox from the same TUI while the first rebuild
waits. It checks that cancellation preserves the first container, that the
second starts with the rebuilt image, and that each job keeps its own output.
It also hides a real creation during image build, verifies the step counter on
**View job** in the **Creating** row, and uses that button to reopen the job.
It checks that Quit explains the active job and that completion leaves the
other sandbox's action menu open. A separate CLI cannot
stop a sandbox while Factory rebuilds or creates it.

Run `node --test tests/test_editor_watch_fallback.cjs` for watcher events,
resource-error selection, abort, close and encoding. For the real browser test,
use a cached Factory image and an extracted copy of the pinned code-server:

```sh
.venv/bin/python tests/browser_editor_watching.py \
  --image FACTORY_IMAGE --code-server /path/to/code-server-4.149.0-linux-amd64 \
  --output /tmp/factory-watcher-results
```

This runs disposable containers with native watching, an isolated `EMFILE` syscall
failure, the polling fallback, and Factory's production editor supervisor with
the fallback installed through its normal payload. It checks Explorer creation, rename and deletion
without refreshing or refocusing, and reproduces the stale list in the failure
control. It never exhausts the host quota or changes kernel limits. The fixture
removes its containers and preserves screenshots and logs in the output directory.

## Local development browser and temporary files

Run the shipped-client regression in disposable containers using a cached Factory
image with browser support:

```sh
.venv/bin/python tests/local_browser_workflow.py --image FACTORY_IMAGE
```

For dependency development, add `--packages /absolute/path/to/pi-packages`.
The fixture uses generated Factory configuration and synthetic model responses.
It checks the shipped Pi CLI: model-visible localhost
instructions, native and Bash `/tmp` writes, a preapproved network request,
reviewed `bash_escalate` server
startup, browser localhost navigation, API POST and popup tabs. Exactly one
review is expected for server startup; localhost browser traffic and scratch
files must require neither network review nor human permission.

Add `--editor-env` to inherit the browser editor’s Node preload configuration
and verify ordinary Node/npm commands and current-chat scheduling.
Scheduling must add no reviewer calls or permission prompts.

Add `--goals` to start the workflow with Pi's `/goal` command and complete it with
`goal_update` after browser verification. The goal has no default turn or cost
limit. It adds no approval requests; the server start still receives exactly one review.

Exercise the browser code shipped in that image, including Chromium routing,
WebSockets, multiple loopback names and external allow/deny behavior:

```sh
podman run --rm --network none --security-opt label=disable --entrypoint node \
  -v "$PWD/tests/local_browser_chromium.mjs:/opt/betterwright/local-check.mjs:ro" \
  FACTORY_IMAGE /opt/betterwright/local-check.mjs
```

For browser lifetime changes, append `--check-idle` to leave a page untouched
for 32 minutes and verify its unsaved state. Also use a fresh FrostPi sandbox
with Developer sites and Scratch VM enabled. Ask Pi to run a Docker website
in the VM and show it. Open the link in the reply, close the viewer tab and
leave the chat idle for 32 minutes. Open the same link in a fresh browser
context, reload the site and interact with it. Verify that stopping the VM
closes the preview and that stopping the sandbox closes the viewer.

The dependency's `browser-network.test.mjs` checks HTTP routing, CONNECT tunnels,
exact loopback addresses and socket cleanup. `reviewer-scheduler.test.ts` and
`conversation.test.ts` cover concurrent review bursts, queue cancellation, hung
providers and independent grants. `test_local_development.py` checks generated
network grants and private runtime placement. No fixture uses real credentials
or restarts an existing sandbox.

## Service connectors

Run `PYTHONPATH=.:tests .venv/bin/python -m unittest test_connector_controls test_builtin_connector_controls test_cli_connector_preview`
for browser descriptors, exact request grants, saved manifests, stale reviews,
SSH host-key preservation and AWS profile snapshots. Then run
`PYTHONPATH=. .venv/bin/python tests/browser_connector_controls.py --output /tmp/factory-connector-screens`
for Chromium discovery, nested navigation, draft preservation, missing-token retry,
review/apply and responsive field rendering. Inspect the resulting list, SSH, AWS,
external-service and review screenshots. These fixtures use synthetic credentials.
`tests/browser_toolbar.py --connectors-only --output /tmp/factory-connector-live`
checks a real Git author update with FrostPi open, verifies the original editor
address and authentication, and removes its disposable sandbox.

Run `PYTHONPATH=tests .venv/bin/python -m unittest test_connectors test_connector_context test_connector_settings test_primary_agents_ui test_aws_profiles` for plugin discovery, saved permissions and the creation form. `test_tui` also checks editing a saved sandbox. The connector fixtures in `tests/render_tui.py` cover creation, saved settings, SSH, AWS and installed HTTPS connectors.

With local rootless Podman, run `PYTHONPATH=. .venv/bin/python tests/connector_live_settings.py`. The fixture uses a temporary workspace, a synthetic keyring token and the shipped connector container. It checks that permissions change while the workspace and connector keep running, disconnect revokes access and a stopped sandbox stays stopped.

With the current native images built locally, run
`PYTHONPATH=. .venv/bin/python tests/connector_native_clients.py`. This starts
Codex, Claude Code and Antigravity with synthetic sign-ins. It checks the launch
instructions and tests allowed, denied and revoked operations from each workspace.

The `--system-prompt` case in `tests/frostpi_editor.py` checks actual model requests
in the same Pi CLI and FrostPi chats. It enables a connector, adds a custom prompt,
changes the SSH destination, then removes both.

## AWS access

The Python suite checks the compiled STS policy, host profile selection, independent profile copies, selective updates, session renewal and the shell network grant. Run the signing tests in the service image with synthetic credentials and networking disabled.

```sh
podman build -t localhost/factory-aws-signer-test ai_sandbox_factory/containers/aws-access
podman run --rm -i --network=none --read-only --cap-drop=ALL \
  --entrypoint python3 localhost/factory-aws-signer-test - < tests/check_aws_signer.py
```

For a live test, use an isolated role, a named empty log group and a stream. Grant `ec2:DescribeRegions` and `logs:DescribeLogStreams` on their appropriate resources. Exercise both services from the sandbox, remove the Logs grant in Settings, then repeat both commands. Verify that EC2 still succeeds and AWS denies Logs. Disconnect and delete the test resources. Record their identifiers and deletion status outside the checkout.

## Profile recipes and application containers

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_profile_services test_profile_replacement test_profile_instructions test_profile_services_ui test_creation_conflicts_ui
PYTHONPATH=.:tests .venv/bin/python tests/profile_services_integration.py
```

The real Podman fixture uses disposable names, project folders and synthetic
provider credentials. It exercises all four workspace agents, read-only applied
recipes, direct SSH with pinned keys, authenticated PostgreSQL access, private
networking, proxy rules, workspace replacement and rollback, Stop/Start, data
persistence and deletion. Pi creation includes an upstream provider failure and
same-name retry through the real creation worker. No host sign-ins are copied.

Review the profile picker, creation summary, profile/service status, status error,
network-conflict confirmation and application-data deletion warning at 80×24,
120×40 and 220×50. Dismiss the profile page while its status query is in flight;
the late result must not update a replacement screen.

Use `tests/profile_services_runtime.py --image WORKSPACE_IMAGE --proxy-image PROXY_IMAGE`
for the runtime checks with cached images on Linux or WSL2. This checks the
service implementation without claiming to rebuild the cached workspace image.
The fixture covers live destination revocation, a stopped proxy relay, direct
SSH/SQL, external IPv4/IPv6 denial and persistent data across Stop/Start.

Run `tests/frostpi_editor.py --image WORKSPACE_IMAGE --code-server CODE_SERVER_DIR
--output OUTPUT_DIR --profile-services` for the shipped browser editor. Its
synthetic model reads the applied profile, tries inner Bash SSH and then uses
the existing reviewed `bash_escalate` path to query PostgreSQL. The regular
profile integration fixture runs the corresponding actual Pi CLI check.

The profile-instruction checks cover the full saved `profile.md`, changes and
removal across launches, retained global user rules and unchanged project
instructions. Naming checks distinguish the main agent sandbox from profile
services and sign-in containers for all four agents, preserve engine resource
names, and compare terminology across user and profile-authoring documentation.
The Codex image suite checks the `developer_instructions` launcher
override, its precedence over trusted project settings through the pinned native
app-server, Unicode and control characters, and actionable diagnostics for the OS
argument limit. The real profile fixture checks managed instructions inside all
four main agent sandboxes and new database data in Create from existing.

The bundled [profile authoring guide](ai_sandbox_factory/containers/dev/profile-authoring/README.md)
has a complete two-host example. Check its manifest, independent Git revisions,
per-service credentials, and read-only documentation delivery to all agents with:

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_profile_authoring test_profile_services
PYTHONPATH=.:tests .venv/bin/python tests/profile_authoring_integration.py
```

The real Podman fixture installs the example, builds and starts both PostgreSQL
hosts, runs the exact documented SSH/SQL commands, checks direct peer access and
isolated data/passwords, and verifies persistent data across Stop/Start. It reads
the authoring guide through the applied read-only mount and copies the bundled
example back to a host folder using the documented command. It leaves project
instructions unchanged and removes its disposable containers, volumes and network.
It then edits and applies the profile, registers an actual Git commit, and creates
a new sandbox from that registered profile. Create from existing must keep the
applied snapshot even after a Library update and invalid unapplied edits. Both
new sandboxes must have separate application data, passwords and volumes; the
original database and editable files must remain unchanged.
The fixture also moves the attached editable folder, verifies that Start reports
its saved path without changing private state, restores the folder and retries.

## Editable profiles

Check the compact service summaries and their optional reference popup with:

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_profile_services_ui
PYTHONPATH=.:tests .venv/bin/python tests/render_profile_service_help.py /tmp/factory-service-help
PYTHONPATH=.:tests .venv/bin/python tests/render_profile_service_help.py /tmp/factory-service-help-mono --mono
```

The UI checks cover help being absent from the main form, opening and dismissing
the popup by keyboard and button, unchanged form values, and profiles without services.
The renderer captures both entry points at 80×24, 120×40 and 220×50.
The Actions menu has one **Container profile…** entry. Its page shows
**Create editable copy…** until a copy is attached, then **View editable copy…**.
It shows **Saved service data…** only when data exists.
The profile hash, copy origin and read-only build-file path are under **More information…**.
Check that dismissing it preserves the page and returns focus to its opener. Browser
and TUI details must agree, including the rebuild guidance when the files are not mounted.
Keyboard checks cover both paths, returning after editing, and redirecting to
an existing job. Returning reads the saved configuration without waiting for the
sandbox list and restores focus to the initiating control. Delayed service-status
successes and failures must not overwrite a refreshed profile page. The action
label and page title must match the saved editable state after returning from
creation, including failure and retry. Agent guidance and recovery errors use
the same available action.
Diff checks use Factory-generated patches with changed, added and removed files,
long lines, Unicode, literal markup and binary-file notices. Added and removed
lines have distinct colours, hunk markers are emphasized, and the original
markers remain readable in monochrome. Wrapped lines must remain complete while
the review scrolls and Back and Apply stay visible.
`render_service_data.py` also captures the full menu with an open
browser editor, a profile guide and alerts.

The prebuilt-images CI job runs the Pi profile lifecycle below. The released-upgrade
job runs Codex commit recovery and saved-service-data checks. Both must pass before release.
The fast service transaction test and Codex integration share the same disk-full
fault at journal publication. Both verify that it fires before the committed
record replaces the durable rollback decision, then check recovery. The integration
also retries the same review and verifies the preserved database and editor connection.

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_profile_edit test_profile_edit_ui test_profile_replacement test_profile_service_changes test_updating
PYTHONPATH=.:tests .venv/bin/python tests/profile_edit_integration.py
PYTHONPATH=.:tests .venv/bin/python tests/profile_commit_integration.py
PYTHONPATH=.:tests .venv/bin/python tests/profile_commit_integration.py --browser-editor /path/to/pinned-code-server.tar.gz
PYTHONPATH=.:tests .venv/bin/python tests/service_data_integration.py
PYTHONPATH=.:tests .venv/bin/python tests/render_profile_edit.py /tmp/factory-profile-edit-ui
```

The real fixture creates disposable Pi, Codex, Claude Code and Antigravity
sandboxes. Pi uses the real creation worker with a provider selected. It checks
the editable mount and managed instructions, invalid JSON, static validation,
changes made after review, real build failure, package application, new hosts,
readiness failure, build/readiness cancellation, interrupted-worker recovery,
and a bootstrap failure after cutover. Rebuild after adding a service must use
the applied snapshot even with invalid unapplied source files. Existing runtime IDs and service data
are preserved on failure; same-name retry and stopped-state application are exercised. It uses synthetic credentials and removes its private resources.
Existing-service checks change the image and environment, write into a candidate
database before failing readiness, cancel preparation, fail workspace bootstrap
after service readiness, and retry successfully. They verify the exact previous
container and untouched data after rollback, retained data volumes after removal,
fresh data when re-adding the same service name, and removal of the final service
and its network while the sandbox is stopped. Pi also kills a replacement worker
and recovers through Start. Delete must remove retained data volumes even when
the applied profile no longer declares services.
The commit fixture injects a disk-full error while publishing the transaction's
commit marker. It verifies immediate restoration of actual container IDs,
running state, settings, database contents and credentials, then retries the same
review successfully and checks exact resource cleanup.
With `--browser-editor`, it opens the actual password-protected editor before
attaching an editable profile. Attachment, Apply and commit-failure rollback
must restore the same URL, password settings and authenticated browser cookie.
Relay regressions reject a conflicting original port without choosing another
address; service-data restore must leave the workspace editor alone. Cancellation
during service preparation must preserve an editor that has not been replaced.
It also checks internal HTTP access with an unchanged service's proxy settings
and exports a retained volume using the command shown in the Delete dialog.
The saved-service-data fixture exercises the CLI inventory, export and restore
against actual service volumes. It checks multi-volume data, retained source and
target data, stopped services, unrelated running containers, rollback and cleanup.
After an interrupted profile worker, ordinary lifecycle actions recover the
pending transaction before changing the sandbox. The real fixture checks Stop
and Start after killing the preparation worker; dispatch tests also cover
Build and Delete using the recovered configuration.
Client launch tests check that Open, Pi and the browser editor also resolve the
pending transaction before selecting a runtime.
The editor-update fixture uses Factory's rootless Podman identity (1000:1000)
for both builds and startup, including when the host has a different UID. It
prints container logs before cleanup if an operation fails.
The standalone validator runs without installing Factory inside the sandbox.

Render the editing folder, empty/error and attached states, the full change
review and its diff, replacement confirmation and no-change review at all three
terminal sizes. Verify Enter, Escape, visible one-row actions and late review
completion after leaving Job details. Inspect the actual screenshots before
committing UI changes.
Applying a reviewed profile must first show its replacement notice, including
at 80×24. Enter confirms; Escape returns to the unchanged review without starting
a job. Keep Review profile changes and Container profile actions within their bounded forms
at wide terminal sizes.

### Portable sandbox settings

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_settings_archive test_frozen_inputs test_settings_transfer test_cli_lifecycle.PortableSettingsCLI
PYTHONPATH=.:tests .venv/bin/python tests/check_button_heights.py test_settings_transfer_ui
PYTHONPATH=.:tests .venv/bin/python tests/render_settings_transfer.py /tmp/factory-sharing-ui
PYTHONPATH=.:tests .venv/bin/python tests/render_settings_transfer.py /tmp/factory-sharing-mono --monochrome
PYTHONPATH=.:tests .venv/bin/python tests/settings_sharing_integration.py
```

The unit and CLI tests cover archive integrity, package identity, recipient
settings and credential choices, and the export, inspect and create commands.
The TUI checks cover Back, cancellation, late results, failed creation followed
by retry, isolation from default search keys, imported folder names, and native-agent
conversion with CLI recipe replay. Inspect the rendered import/export, folder and connection forms at all
three terminal sizes in colour and monochrome. Browser export is covered by the
browser toolbar checks below, including failed downloads and navigation during export.
The integration fixture requires rootless Podman on Linux and OpenSSL. It
exports a customized Developer + PostgreSQL sandbox, deletes the sender and
its ZIP after staging, then creates a recipient with conflicting Library
entries. It checks the running database software, fresh service credentials
and data, and a real HTTPS provider request through the credential companion.
A synthetic HTTP 503 exercises rollback and retry with the same sandbox name.
The fixture verifies cleanup of its containers, volumes, networks and generated
images. Shared build images remain available for subsequent runs.

### Shared editable profiles

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_copy_settings test_profile_edit test_profile_services_ui test_profile_edit_ui
PYTHONPATH=.:tests .venv/bin/python -m unittest test_copy_help_ui
PYTHONPATH=.:tests .venv/bin/python tests/profile_sharing_integration.py
```

The real fixture creates Pi and Codex sandboxes using the same editable folder,
including a copy of a shared copy. Broken pending JSON must not affect creation
from the applied snapshot. It checks shared Git history and file edits, separate
homes, database data and passwords, Apply to one sandbox without updating its
peers, and a later Apply against another sandbox's own revision. Deleting the
original must keep the shared folder, history and working peers. It verifies
cleanup of its labeled containers, volumes and networks. Unit tests cover all
four agents, an absent or changed source, workspace overlap, the creation flag,
stable checkbox help and the summaries of both copy choices.
The Web Search API key checkbox is hidden
when the source has no saved Web Search keys or uses a native coding agent;
a stopped Pi sandbox with saved keys shows how to enable copying. Opening the
dialog or continuing without the checkbox selected must not export any keys.
The source lifecycle lock protects configuration and package copying and is
released before image builds. An active source update is refused with a useful
message; an interrupted source transaction is recovered before its applied
snapshot is selected. The copy picker excludes unfinished creations. Gate a
search-key read and check that choices stay fixed, Cancel remains responsive,
late results cannot dismiss another screen, and a failed read preserves choices
for retry. After focus and layout settle, short errors must remain visible;
long diagnostics must retain every line and leave the actions visible.
The compact copy dialog keeps only the source and relevant choices visible.
Its **More information…** popup preserves the profile, file, data and sign-in
explanations. Check help for the selected source, conditional service and shared
folder sections, both dismissal paths, unchanged checkbox values and focus,
and disabled help while a copy is being prepared. Render these states with
`render_profile_edit.py`, including its monochrome mode. Error captures execute
the real copy failure handler. Check rendered monochrome title styles, available
help height, aligned actions and keyboard scrolling; long errors must not leave
an offscreen checkbox receiving keyboard input.

### Semantic text styles

`test_tui_layout` checks bold field labels, plain input values, underlined section
headings, separated command blocks and readable monochrome errors at all three
terminal sizes. Read-only facts use `Details` so label emphasis never changes
the literal value. `Command` separates runnable commands from help text.
Review the profile pages with `render_profile_edit.py` and the creation,
settings, provider, connector, editor, document-search and history fixtures in
`render_tui.py`. Inspect populated and error states as well as empty forms.

Run the actual Pi RPC and shipped FrostPi webview profile tools with the fixture's
cached Pi image and a matching code-server binary:

```sh
PYTHONPATH=.:tests .venv/bin/python tests/frostpi_editor.py --image "$PI_IMAGE" --code-server "$CODE_SERVER" --output /tmp/factory-profile-client-check --profile-edit
```

The synthetic model drives real read, write and Bash tools to change a package
and add a service. Both clients run the documented validator, commit the editable
profile and push to a disposable local Git origin after a diagnostic failed push
and retry. They attempt a write to the read-only applied record, which must remain
unchanged. No remote account is used.

For an explicitly authorized live authoring check with the host's Claude sign-in:

```sh
PYTHONPATH=.:tests .venv/bin/python tests/profile_edit_opus.py --live --output /tmp/factory-profile-live-check
```

The live agent reads the bundled guide, repairs invalid JSON, edits package and
service recipes, validates, commits and pushes to an authorized disposable local
origin, and explains the user's review/apply steps. The fixture applies those edits
and checks the package and SQL service. A fresh model session after restart reads
the original/applied/editable profile context and existing maintenance instruction. Keep its model output
outside the checkout. This opt-in check uses the account's model quota.

Check an editable folder on a Windows-backed WSL2 filesystem with cached images.
Use a Pi image with the matching Factory bootstrap from the revision under test;
an older image cannot validate the new managed profile context:

```sh
PYTHONPATH=.:tests .venv/bin/python tests/profile_edit_mounts.py --image "$PI_IMAGE" --proxy-image "$PROXY_IMAGE" --profile-root /mnt/c/Users/Public
```

This checks host/agent writes, standalone validation, managed instructions,
read-only applied files and retained profile files after sandbox deletion. To
also check Git history, local-origin pushes and dirty edits across restart, add
`--git-maintenance` and use a parent folder in the Linux home, for example
`--profile-root "$HOME/sandbox-profiles"`. Git requires lock-file metadata changes
that some Windows drive mounts reject. These checks use cached images and do not
establish an image-build result.

### Browser toolbar

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_browser_shell test_settings_controls
PYTHONPATH=.:tests .venv/bin/python -m unittest test_browser_features test_skill_library test_web_access
PYTHONPATH=.:tests .venv/bin/python -m unittest test_settings_batch test_settings_batch_recovery test_settings_workspace_ui
PYTHONPATH=.:tests .venv/bin/python tests/browser_combined_settings.py --output /tmp/factory-combined-settings
PYTHONPATH=. .venv/bin/python tests/browser_editor_navigation.py
PYTHONPATH=tests .venv/bin/python tests/browser_command_palette.py
PYTHONPATH=tests .venv/bin/python tests/browser_chat_startup.py
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar_controls.py --output /tmp/factory-toolbar-controls
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar_visual.py --output /tmp/factory-toolbar-visual
PYTHONPATH=.:tests .venv/bin/python tests/browser_category_hierarchy.py --output /tmp/factory-category-hierarchy
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar.py --output /tmp/factory-toolbar
PYTHONPATH=.:tests .venv/bin/python tests/browser_provider_replacement.py --output /tmp/factory-provider-replacement
PYTHONPATH=.:tests .venv/bin/python tests/browser_provider_replacement.py --local --output /tmp/factory-local-provider-replacement
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar.py --overlay-only --output /tmp/factory-toolbar-overlay
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar.py --features-only --output /tmp/factory-toolbar-features
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar.py --agent codex --output /tmp/factory-toolbar-codex
PYTHONPATH=.:tests .venv/bin/python tests/browser_editor_updates.py --image WORKSPACE_IMAGE --proxy-image PROXY_IMAGE
```

The provider replacement check uses a private installation and an older base profile.
It applies Web Search and two groups of destinations together, then verifies the
saved settings and the reconnected editor with a local model catalogue.

Combined-settings checks exercise global drafts, grouped review, one configuration
replacement, separate credential/package results, stale reviews and endpoint-bound
keys. They force completion after navigation and after another job replaces the
shared status slot. Request controls also verify that editor reconnection preserves
the next editable draft while Apply waits for the active job to finish.
The real-engine ownership check runs during fresh-sandbox CI:

```sh
PYTHONPATH=.:tests .venv/bin/python tests/settings_batch_ownership.py --image WORKSPACE_IMAGE
```

It kills the owning worker during a controlled container command and verifies
that the surviving engine client retains both lifecycle and job ownership until
its command finishes. It uses no package download or account credentials.
`settings_requests_lifecycle.py` starts with a restricted sandbox without local
ports. It requests one loopback service through the installed client, verifies
its response through Squid and checks that another port stays blocked. On Linux
it also omits the new gateway's host entry once and verifies rollback, the failed
receipt and a successful retry. It separately checks live policy repair on an
already configured port and approves a grouped destination and Web Search
request through the production receiver and worker, then verifies the saved rules,
search result and a file saved through the reconnected authenticated editor.

`PYTHONPATH=.:tests .venv/bin/python -m unittest test_ssh_help_ui` checks the
SSH setup help and GitHub shortcut at 80×24, 120×40 and 220×50. It covers duplicate
and conflicting aliases, creation and saved-sandbox instructions, scrolling,
Close/Escape and preserved unsaved destinations without importing a private key.

The editor navigation fixture runs the shipped toolbar and relay against a temporary
editor that redirects to a saved folder or workspace. Install the Playwright browsers
with `.venv/bin/playwright install chromium firefox`. It runs both by default. Use
`--browser firefox` or `--browser chromium` to select one.
The fresh-sandbox CI job runs both before its container lifecycle checks.
The command-palette fixture checks keyboard selection in both browsers and inside
the editor iframe while the option moves or the menu disappears. It verifies that
lost focus and a changed selection cannot send Enter to another control, including
changes after the
initial readiness check. A closed menu counts as completion only when the
intended result is independently visible.
Chat startup also forces an existing draft, visible onboarding and a command that
opens onboarding before a composer exists. Each path must end with the focused
composer; restoring a draft must not create another session or erase its text.
New-chat checks publish the title and an empty editor before process readiness;
the shared helper must wait for the selected Pi process to become ready.
Settings-request recovery opens its known root file through Explorer and verifies
the actual saved contents, independently of Quick Open initialization.

The visual fixture checks that the editor fills the viewport without outer scrolling
when the notch is collapsed, hovered or expanded, including in full screen.
Use `--overlay-only` to check the shipped editor at desktop and phone widths.
It opens a file and the command centre, exercises keyboard disclosure, and
captures the notch and expanded toolbar over the editor.

The browser fixture creates its own prebuilt sandbox, opens the shipped editor
and FrostPi, and applies changes through the host toolbar and real CLI workers.
It checks review/cancel, stale settings, replacement, live destination updates,
package-manager failure and retry, approval and feature changes, and persistent
addresses and sign-in. It forks the profile, applies a Dockerfile edit, checks
the resulting file inside the container, and verifies FrostPi accepts a draft
after replacements.
Category checks preserve the shared TUI/browser hierarchy, exercise partial and
whole-group selection, filtering, keyboard controls and draft/review payloads.
The real `--features-only` fixture saves and clears a category group through the
network worker without replacing the editor. `--categories-only` runs that flow alone.
The `--features-only` fixture checks Pi search providers, endpoint-bound keys,
masked review, key-write failure and retry, and key rotation without replacement.
It removes and restores the key in Only-provider mode, checks that search stays
disabled without a ready provider, and reloads the actual editor after each change. Pi CLI
sessions report their tools and commands with the feature off, keyless and ready,
without sending a model request.
It discovers, imports, updates and removes a real skill, verifies its installed
files and checks FrostPi after each change. It also tests the toolbar tab's
hover and keyboard feedback at desktop and narrow widths.
Screenshots cover desktop, narrow and short windows; inspect them for readable
controls, keyboard focus and visible actions. Add `--headed` for desktop review.
The native-client variant accepts `codex`, `claude` or `agy`. It opens the actual
extension, saves approvals and web search, checks the required restart notice,
and verifies the editor stays running. It makes no model requests or host sign-in copies.
The controls fixture checks all four agents, overlapping preview/apply requests,
external settings changes and draft preservation without an engine. The visual
fixture renders every section at desktop and narrow sizes, plus a 200%
zoom-equivalent viewport and forced colours. It exercises category filtering,
selection, keyboard dismissal, profiles and review. Inspect the generated images;
geometry assertions alone do not establish visual quality.

The HTTP tests reject foreign origins, missing authority, reused pairing links,
unknown fields and superseded reviews. Browser checks exercise cross-origin
editor access, inherited popup storage and fullscreen isolation. Worker-death
checks distinguish a stopped supervisor from a still-running CLI child.
Skills discovery checks cancellation during process creation and communication,
including reaping Git helpers before removing staging files.
The editor-update fixture verifies toolbar continuity during actual startup and
editor failures, rollback, ordinary rebuilds, and stopped or unopened editors.
All runtime fixtures remove their own containers, volumes and networks.

New settings must pass the catalogue completeness check: expose an appropriate
control or name its dedicated workflow. See [extending browser settings](docs/architecture.md#browser-settings-controls).

## Repository connections

```sh
PYTHONPATH=.:tests .venv/bin/python -m unittest test_repositories test_repository_access test_repository_api test_repository_store test_repository_http test_repository_broker test_repository_client test_repositories_ui
PYTHONPATH=.:tests .venv/bin/python tests/render_repositories.py /tmp/factory-repository-ui
PYTHONPATH=.:tests .venv/bin/python tests/render_repositories.py /tmp/factory-repository-mono --monochrome
PYTHONPATH=.:tests .venv/bin/python tests/browser_repositories.py --output /tmp/factory-repository-browser
PYTHONPATH=.:tests .venv/bin/python tests/browser_toolbar.py --connectors-only --output /tmp/factory-repository-live
PYTHONPATH=. .venv/bin/python tests/repository_credentials_container.py --image TESTED_CONNECTOR_IMAGE --client-image TESTED_WORKSPACE_IMAGE
```

The transport fixtures use a synthetic TLS service and real `git-http-backend`.
They exercise clone/fetch/push, chunked packs, host branch/tag rejection, read-only
access, token binding, API grants, diagnostics, redaction and cancellation. No
hosting account or private repository is accessed. Host permissions and token
availability are documented from the hosting services; synthetic tests do not
verify a user's branch rules.

The live browser check creates a disposable sandbox, opens the shipped editor
and FrostPi, applies repository access without reloading the editor, tests the
installed helper and host-only token setup, removes access and checks cleanup.
Review color and monochrome TUI captures at 80×24, 120×40 and 220×50, including
help, invalid input, saved tokens and cancelled edits. Browser checks cover typed
row values, optional groups, retained drafts, narrow layout and console errors.

The credential-container fixture checks token persistence, explicit forgetting and
stopped-sandbox inspection without enabling networking or publishing a workspace
socket. With `--client-image`, it also sends GitHub and GitLab requests through
the installed workspace helper and actual companion to a synthetic TLS service.
It verifies the upstream authentication, read-only enforcement and token redaction.
Use `--candidate-index FILE` instead of `--image` to select the exact published
connector digest. The fresh-sandbox CI job runs these checks and the browser
repository flows. The fixture removes its containers and private volumes. The native connector
fixture also checks repository instructions in the actual client launch; pass
`--agent codex --image codex=TESTED_WORKSPACE_IMAGE` to reuse a tested image.

## Voice input

`test_voice_input` checks the selected local transcription route, speech-only versus
shared chat ports, generated FrostPi settings, network grants, invalid choices and
disabling the feature. Run it with `test_settings_controls`, `test_copy_settings`,
`test_settings_transfer`, `test_cli_local_models`, `test_frostpi_editor_defaults`
and the inference broker suite. The broker suite checks multipart audio bytes,
content-type boundaries and companion-only credentials alongside denied paths. Streaming checks send 96 MiB without whole-body buffering, preserve an early split server rejection before upload EOF, and cancel a backpressured upload before completing the next request. The existing buffered-route limits remain covered separately.

FrostPi owns browser capture, transcript delivery and their unit/DOM tests.
For an installed-editor check, use a disposable editor profile and a deterministic
browser microphone. Confirm spoken audio reaches the selected ASR service and
returns to the existing draft without sending it. Check typing, switching chats,
cancellation and a late permission result. Test the actual FrostPi content frame
inside a cross-origin wrapper both without microphone delegation and with the
production toolbar's exact-origin delegation; inspecting only the VS Code wrapper
frame does not establish the content frame's microphone access. Keep the general
code-server port proxy disabled. Never restart a user's sandbox for this check.

## Voice provider checks

Run `test_voice_input`, `test_voice_input_ui`, the speech discovery cases in
`test_browser_shell`, and `node --test tests/test_inference_broker.mjs`.
For settings navigation changes, also run the complete `test_tui_layout` and
`test_cli_parity` suites through `tests/check_button_heights.py` on minimum and
latest stable Python; these retain the independent category-order contracts.
These use synthetic data and no account credentials. The existing browser CI
job also runs:

```sh
PYTHONPATH=.:tests python tests/browser_voice_input.py --output /tmp/factory-voice-controls
```

Browser checks edit
the source/port before discovery, switch sections while it is in flight, retain
typed model IDs on failure, and choose the newly returned speech model.

For an explicitly authorized live check, use a short synthetic spoken phrase
with the chosen service through the inference companion. Verify that the
transcript reaches FrostPi's draft without being sent and that provider keys
are absent from client settings, environment and returned diagnostics. A public
catalogue response alone does not establish transcription support. Exercise
both browser recording codecs and WAV where the provider supports them.

## Native web manager prototype

Run the HTTP, private-record and controller regressions with the owning runner:

```sh
.venv/bin/python tests/check_button_heights.py test_manager test_manager_jobs test_manager_requests test_settings_controls test_settings_requests test_browser_shell test_cli_parity
npm run lint --prefix ai_sandbox_factory/web_ui
npm test --prefix ai_sandbox_factory/web_ui
npm run build --prefix ai_sandbox_factory/web_ui
```

Run the Python selection on the declared minimum and latest supported Python.
The tests include real controller startup and same-root attachment, rejected
singleton takeover, pairing/origin checks, combined preview, revision conflicts
and failed-write recovery. They do not start sandbox containers.

`tests/browser_manager.py` exercises the built app through Chromium against a
**disposable saved configuration** named `project-dev`. It changes a private draft,
reviews three areas, reloads and recovers that exact draft, checks keyboard
cancellation of discard, and asserts the saved sandbox configuration is unchanged.
It requires Playwright and its matching Chromium installation. Pass a fresh pairing
link from the disposable root, never a link to someone’s active editing session:

```sh
.venv/bin/python tests/browser_manager.py --url "$FACTORY_TEST_PAIR_URL" \
  --state-root /tmp/factory-web-demo/state --output /tmp/factory-web-browser
```

The fixture saves screenshots at desktop and narrow widths and reports console
errors. It explicitly discards only its own draft after testing failure recovery. Use `--browser firefox --smoke` for the focused pairing, inventory, settings and
narrow-layout smoke. This draft fixture does not exercise Apply or lifecycle.
See [web manager usage](docs/web-manager.md) for current capabilities.

The navigation regression starts its own controller and uses the built assets:

```sh
.venv/bin/python tests/browser_manager_navigation.py --output /tmp/factory-web-navigation
```

It holds a draft save while navigating, rejects that save, retries it and recovers
the acknowledged draft. It also delivers a settings reply after navigation and
checks that a failed settings read offers a working retry without replacing the
current view. Run it on the minimum and latest supported Python, including from
another directory with a shadow package on `PYTHONPATH`. It starts no containers
and checks the narrow error layout and browser console.

Native troubleshooting has focused owner and packaged-browser checks:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_diagnostics test_manager
.venv/bin/python tests/browser_manager_diagnostics.py --image "$FACTORY_TEST_IMAGE" --output /tmp/factory-web-diagnostics
```

Run the changed harnesses on the minimum and latest supported Python. The browser
fixture requires an already installed image with `/bin/sh`; it creates and removes
two labelled containers without building a sandbox or calling a model. It exercises
the native log helper, stderr, same-name container replacement, stale replies,
keyboard tabs, narrow navigation and removed-container retry. A private engine
wrapper then gates only log reads while the real manager stops through its control
socket and SIGTERM. Both paths must reap the reader. The owner checks force
cancellation during process creation, lookup and reading, queued disconnect,
repeated cancellation during cleanup, output-window boundaries and redaction.

Document-search configuration has focused shared-owner and rendered checks:

```sh
.venv/bin/python tests/check_button_heights.py test_document_search_controls test_document_search_ui test_embedding_models test_embedding_routes test_manager test_browser_shell
.venv/bin/python tests/browser_manager_document_search.py --output /tmp/factory-web-document-search
```

Run the changed harnesses on the declared minimum and latest supported Python.
The browser fixture owns a disposable sandbox, applies semantic-search and resource
changes together, checks the installed embedding environment, and returns to keyword
search. Controlled catalogue replies exercise stale results, typed-model retention,
failure and retry without external inference. It checks narrow layout and removes
its containers after closing the browser and controller. The owner tests separately
exercise the authenticated catalogue route, fixed provider paths, public versus
managed lifecycle ownership, and draft autosave while metadata is in flight.

`tests/test_manager_jobs.py` forces admission/retry and receipt-publication races.
Its child-process helper uses the real detached settings workers while substituting
only the final synthetic mutation. It kills a waiting supervisor and, separately,
the batch child between local and root terminal writes. Confirmed steps and exact
bound completion proofs must survive. It also tests rejected mixed request/web
authority alongside normal request settlement.

For an unmocked browser-to-worker preference update and result recovery:

```sh
.venv/bin/python tests/browser_manager_apply.py --output /tmp/factory-manager-apply-check
```

This creates a fresh saved Codex configuration, changes its next-launch approval
preference through the real browser and worker, restarts/re-pairs the controller,
and verifies the root result after deleting only the fixture’s sandbox state.
It starts no containers and uses no credentials or model calls. This test does
not establish container replacement or agent-request delivery coverage.

The request suite uses the production receiver, decision owner and delivery
finalizer. Forced-order tests cover a live worker after a lost startup reply,
lock continuity, rejected input before handoff, receiver commit with a lost
reply, and independent execution and delivery failures. Both accepted and
rejected requests retain manual drafts. For the built browser review and decisions:

```sh
.venv/bin/python tests/browser_manager_requests.py --output /tmp/factory-manager-request-check
```

This browser fixture checks multi-area confirmation and rejection through actual
HTTP routes and request authority, hostile reason text, desktop/narrow layouts
and draft preservation. It starts no containers and calls no models; its already
available approval does not establish a runtime-changing installation or replacement.

For a real container-backed request mutation using an existing prepared image:

```sh
.venv/bin/python tests/browser_manager_runtime.py --image "$FACTORY_TEST_IMAGE" \
  --output /tmp/factory-manager-runtime-check
```

This owns a uniquely named disposable workspace and request companion. The
installed helper submits an installation request; the browser approves it and
the real worker installs `hello` through APT. The fixture verifies execution,
receiver delivery, unchanged container identity and a preserved workspace file,
then removes its containers and request volumes. It uses ordinary Debian package
repositories and no model or account credentials. It does not test replacement.

For the native browser lifecycle and its owned worker boundaries:

```sh
.venv/bin/python tests/check_button_heights.py test_manager_lifecycle test_manager_jobs test_manager
.venv/bin/python tests/browser_manager_lifecycle.py --image "$FACTORY_TEST_IMAGE" \
  --output /tmp/factory-manager-lifecycle-check
```

The focused suite checks the actual fresh worker command and inherited ownership
descriptor, supervisor death while a finite child retains the lifecycle lock,
lost startup acknowledgement, terminal-result write failure, stale review rejection
and diagnostic redaction. The browser fixture creates a
fresh saved configuration and selects the supplied prepared image through its
saved image-reference field. Actual Start reaches readiness; Stop/resume retain
container identity and a private-home file. Named deletion removes the owned
containers and volumes while keeping the project, web draft and root job result.
The fixture also checks the narrow deletion review and cleans its own resources.
It uses no accounts or model requests. Creation is not covered by it.
Add `--open-editor` to open the saved browser client from both stopped and running
sandboxes through their actual workers, then save a Git commit identity in Settings
and verify it after the reviewed container replacement preserves the private home
and project. It exercises the existing toolbar,
installed browser editor and FrostPi composer or empty-session home. This checks a blocked popup without
minting a code, exactly one intended tab with no opener, and an unpaired public
navigation that cannot obtain the editor frame. Stop immediately afterward must
finish without a leaked daemon lifecycle lock. Pairing codes must not appear in
the saved job history or worker log. Open's focused owner tests also reject
changed client preferences, root identities and container bindings.


### AWS access profile Library

```sh
.venv/bin/python tests/check_button_heights.py test_manager_aws test_aws_profiles test_manager_library test_manager_skills
.venv/bin/python tests/browser_manager_aws.py --output /tmp/factory-web-aws
```

Run the owner checks and browser harness on the minimum and latest supported
Python. The browser fixture uses actual authenticated HTTP, native detached
profile saves and recoverable drafts. It covers create/edit/duplicate, stale
edit rejection, lost admission replies, exact retry, navigation, unavailable
selected targets and narrow layouts. The multi-target preview uses the native
producer with a simulated prepared-client measurement; it makes no AWS calls.

Owner checks exercise the real native preview and saved-job boundaries, with
an autospecced update operation. They force recreated targets, changed settings
and installation state, partial results, stale recovery readers, post-handoff
errors and lost save results. Native AWS access and companion tests remain the
separate enforcement checks for role assumption and signed operations.
