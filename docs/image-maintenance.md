# Maintaining Factory images

Factory checks available versions and scans its published images daily. New
stable versions prepare an update through the existing candidate workflow.
Each Monday it also refreshes cached OS packages. A relevant finding in a current
image can start that OS refresh earlier. Daily scans inspect the published set;
the blocking security gate applies to the replacement candidates. An already
verified pending update is not rebuilt merely because the old release still has
the findings it fixes.

Daily scans cover the current image index, the two latest releases with prebuilt
images, and verified pending updates. Shared digests are scanned once. Older
releases keep their original evidence.

The workflow publishes **candidates**, tests their exact digests, then prepares one **Update tested Factory container images**
PR when automatic PR creation is enabled. Otherwise it prints the verified
branch’s comparison link for manual PR creation. Merging that PR runs
the normal release checks. A build or a successful version command alone does
not qualify an image for promotion.

Candidate builds compare the inputs for each image with the promoted set.
Unchanged images keep their verified digests and original build records. Their saved
package inventories are rescanned with the current vulnerability database. Changed
inputs, a missing image or missing verification records trigger a rebuild of that
image. A failed registry or scanner request stops the run with its diagnostic.

The AWS CLI build stage uses AWS's official `docker.io/amazon/aws-cli` image,
pinned by version and digest. Trusted CI builds and update checks use the configured
Docker Hub credentials for base-image pulls. Pull-request checks do not receive
those credentials. Published Factory images are still verified with anonymous pulls.

The Pi stock build uses the verified common Pi base. Updating FrostPi rebuilds
the two Pi images. Weekly OS-package refreshes can change every image’s inputs
and require a complete rebuild.

## What updates

- Pi, Codex, Claude Code and Antigravity. Controller and advisor images share
  the same native-agent pins.
- code-server, Betterwright and the other pinned npm tools, Python document
  packages, mitmproxy, AWS CLI and fd.
- Base-image digests within the selected Node, Python and Debian families,
  OS package updates, and bundled npm and pip versions. New stable npm majors
  are considered and must pass the same installation and client checks.
- Security-package declarations and locks, their matching Sandbox Runtime and
  Bubblewrap sources, host Python dependencies, recipe installers and the CI
  scanner. Dependabot prepares grouped updates to GitHub Actions.

Compatible npm transitives and Python locks are resolved during checks as well
as updates. Python lock compilation uses the Python minor selected by the
container recipe. A small dependency update does not invalidate every image's
OS-package cache; that remains part of the weekly or security-triggered refresh.
The lock compilers run in rootless Podman using the official Node and Python
images selected by those recipes. They receive staged inputs and an output
directory, with no access to the checkout or publication credentials. The host
validates their lockfiles and keeps its own dependency declarations.

Factory's patched extension repositories keep their reviewed forks. Maintenance
can consume a newer fork main revision; it does not replace the fork or merge
upstream changes. The security repository owns its dependency-refresh PRs and
checks source compatibility and the packaged Pi/FrostPi consumer before merge.
Factory verifies that repository's nested dependencies and native sources even
when its main commit has not changed. FrostPi prepares weekly upstream-sync draft
PRs in its own repository, retaining the fork changes for review and testing.
User profiles and provider packages remain
outside this workflow.

Code-server 4.149.0 includes the upstream [workspace-initialization correction](https://github.com/coder/code-server/pull/8178),
so Factory uses its vendor assets directly. For existing code-server 4.146.0 installations,
Factory retains the verified correction in a separate script with its own cache
identity. Prebuilt images and local or existing installations use the same helper.
A running editor is left unchanged.
Editor updates check compatibility before changing either architecture's pin.
A published build containing both upstream corrections uses the vendor assets
directly. Unknown or incomplete implementations stop the update for compatibility
review. The real browser workspace tests remain required.

The updater reports previous and available versions. A failed resolver keeps
its component unchanged for diagnosis, but an incomplete update cannot be
promoted. Immediately before a new stable tag is published, Factory checks
current upstream versions again and records the source commit, image-index hash
and version results. A newer release or unresolved check stops publication;
refresh and test the affected candidate before retrying. Retrying an already
published tag completes its original image and evidence publication.

## Run or review an update

Open **Actions → Factory image maintenance → Run workflow** and select `main`.
The default checks versions and scans, then prepares candidates for changed
dependencies or urgent image fixes. Enable **Also refresh cached OS packages**
when you intend to refresh those layers too; this can rebuild every image.
The Monday schedule includes that OS refresh automatically.

Automatic PR creation requires the repository's GitHub Actions PR-creation
permission and the Actions variable `FACTORY_AUTOMATED_PRS=true`. GitHub bundles
creation with its workflow-approval permission. Factory's workflow never approves
or merges PRs. Leave the variable unset for manual PR creation.

The automatic PR links to its verification run. For a manual PR, use
`.github/image-maintenance.json` on the verified branch and the run's
`weekly-image-versions` artifact. Check the version table, blocked components
and image-scan reports before merging. A candidate's code, pins and image list
must match what was tested. If they change during review, rebuild and retest.

To repair a prepared candidate without rebuilding unaffected images, run
**Factory image candidates** on its `codex/image-maintenance-staging-…` branch.
Enable publication and set `reuse_from` to the full commit SHA that
recorded its previous candidate index. Factory requires that commit in the branch's
history and checks its index against the original run artifact before reusing any
image. Changed recipes are rebuilt; reused images are rescanned. Test the resulting
complete image set and current code before updating the PR.
After recording that index in the branch, run **Checks and release** there with
**Test the published candidate index committed on the selected branch** enabled.
This uses the same candidate-image checks as the automatic maintenance run.

Checks cover actual installed versions, anonymous digest pulls, first-launch Pi
and FrostPi, provider creation and failure/retry, restricted networking,
credential isolation, custom profiles and editor continuity. Native-agent checks
run the vendor executables against synthetic authentication and service fixtures.
They do not claim to test a live subscription or vendor model. Run the affected
live-client check in [TESTING.md](../TESTING.md#native-agent-regression-checks)
before approving an agent update that needs that verification.

## Vulnerability reports and ignores

Trivy records package inventories and rescans them with its current vulnerability
database. The reports retain every finding. Agent/editor image findings are informational
(`pi-common`, `pi-stock`, `native-common`). Credential-companion and gateway
candidates are blocked by fixable High/Critical findings and CISA-listed
known-exploited vulnerabilities unless a scoped exception has been reviewed.
A finding identifies installed software; it does
not establish that a Factory protection has failed.

Authenticated editor startup, file grants, restricted networking and companion
credential isolation remain blocking tests for every release. A demonstrated
failure of these protections blocks promotion regardless of the image role.

Document a reviewed exception in `.github/image-security-exceptions.json` with
its vulnerability ID, package, installed version, image role, exact scan target
and reason. Record when it was reviewed with `reviewed_on`. Each entry applies only
to that combination; it does not hide the finding from the report. Add
`review_before` only when the exception should expire. A newer package version or
a different finding requires its own review. Fixed findings do not remain blocked
by an obsolete entry.

Use upstream releases and this reviewed ignore list for upstream-bundled findings.
Factory does not maintain custom vendor security patches or dependency overrides.
Workspace reports need no per-CVE ignore entries.
Scanner or advisory-feed failures remain failures, never a clean result.

Downloaded native executables may not expose enough package metadata for full
scanner coverage. Their explicit version checks and vendor updates remain
necessary. A clean scanner report is not a guarantee that every binary was
recognized.

## Failure emails

**Factory failure notifications** reports failed and timed-out runs of this
repository's checks/release, image-candidate and maintenance workflows. It posts
one comment per failed run attempt on the issue selected by the repository
Actions variable `FACTORY_FAILURE_ISSUE`, mentioning the repository owner.

Enable email for **Participating, @mentions and custom** in GitHub notification
settings. Keep the configured issue open. No SMTP service is required. Actions'
**Failed workflows only** emails are a useful additional notification, but their
recipient depends on who triggered the run.

To resend a missed notification, run **Factory failure notifications** with the
failed run ID and attempt. The notifier ignores an attempt it already reported.
It reads run metadata only; it never executes a failed pull request's code or
reads its artifacts. Notifier failures remain visible in Actions.

A pending PR still needs its final review. The daily check distinguishes waiting
for review from a failed or overdue weekly cycle. GitHub schedules are best
effort; an outage that prevents all workflows from running also prevents these
notifications from running.

## Older images

Keep every digest referenced by any Factory release. Release image tags are
never moved, and each GitHub Release retains its image index, component inventories
and scan evidence in `factory-image-evidence.tar.gz`, beyond the lifetime of Actions
artifacts. Publishing a candidate
never moves a released digest or updates a running sandbox. The release's image
index records that release's set; select an earlier release for an image rollback.

`python scripts/image_maintenance.py retention` reports the complete released
keep-set. It does not delete images.
