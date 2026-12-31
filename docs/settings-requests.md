# Sandbox settings requests

An agent can request additional network destinations, Web Search, Debian
packages, GPU access or a scratch VM. You review each change and its effect
before approving it unless you have delegated that specific scratch VM action.

Each sandbox has one pending or applying request, shared by its sessions and
subagents. The agent can check its status and cancel it while pending.

## Review in Factory

In the browser, click the bell beside the top toolbar handle to open the request.
The label shows **Request**, **Applying**, or the update’s failure status. The
chevron beside it opens the toolbar; **Settings request** also opens the review there.
In the TUI,
choose **Alerts → Review request…** beside the sandbox, or open **Settings → Settings request**.
The indicator appears without opening a dialog or moving keyboard focus.

Review the listed changes and runtime effects. Choose **Approve changes** or
**Approve installation** to proceed, or **Reject request** to decline.
**Confirm available** clears a request whose destinations or search setting are
already available. An accepted update continues if you close
the review. Open the request again to check its result and any diagnostic output.

Package requests list the names under **Packages to install** and the immediate
effects under **What will happen**. **More information** explains repository
access, trust, future builds and recovery without filling the review with guidance.

If Web Search needs setup, **Configure Web Search** opens the existing settings.
Save that setup, return to the request and choose **Refresh request** to review it.

## Review from the CLI

```sh
ai-sandbox-factory requests list
ai-sandbox-factory requests show demo
ai-sandbox-factory requests review demo REQUEST_ID
ai-sandbox-factory requests approve demo --review REVIEW_ID
```

Use the request ID shown by `list` or `show`, then the `review_id` returned by
`review`. Add `--json` for structured output. A changed request or settings revision
requires a fresh review.

To reject a pending request:

```sh
ai-sandbox-factory requests reject demo REQUEST_ID
```

The result distinguishes applied settings, rejection, cancellation, failure and
interruption. Detailed update errors are available to the user; the agent receives
the operation, outcome and next step. Factory retains an interrupted result for
review instead of automatically repeating the change.

## Available changes

- **Allowed destinations:** adds exact hostnames or IP addresses and ports, preserving existing
  destinations and website categories. Unrestricted networking needs no rule
  for ordinary internet destinations.
- **Host web services** can use `host.docker.internal` with the service’s port
  when the container engine provides that name. To reach a specific IP, request
  the address and port directly. Neither choice sets up a model provider.
- **Local model servers** use `local-model.internal:<port>` in a destination
  request. This address uses the Restricted workspace gateway. Review the port
  carefully because it can reach a local service on your computer. Adding a new
  port replaces the gateway and main agent sandbox and stops running tasks.
  Project files, private home data and saved chats are kept. If the port is
  already configured and only its rule is missing, the workspace keeps running.
  If a rule exists without a gateway, request the same address again to enable it.
  Factory checks the gateway mapping. The service itself must be running when
  you connect.
- **Web Search:** Pi uses the provider and search mode configured for this sandbox.
  If setup is missing, configure Web Search and review the request again. After
  the request to enable it is applied, start a new Pi or FrostPi chat to use the
  new tools. Existing conversations keep their saved tools and remain available.
  For Codex, Claude Code and Antigravity, restart the selected agent to use the
  saved search setting.
- **Install system packages:** installs the named Debian/APT packages and required
  dependencies in the running sandbox. Package scripts can run as root inside the
  sandbox, and APT can upgrade installed packages. This operation cannot remove
  packages or change repositories. Factory checks APT’s configured repositories
  and includes missing HTTP/HTTPS hostnames and ports under **Allowed destinations**
  in the same review. Approval applies those rules before installation; it keeps
  Restricted mode and existing rules. If network requests are unavailable, allow
  the listed destinations in Settings before approving installation. If a repository is blocked,
  include its hostname and port as an Allowed destinations change in the request.

Installed packages remain until the container is replaced. To include them in
future builds, edit the container profile. A failed or interrupted install can
leave some packages installed; inspect the diagnostic before submitting a fresh
request. The editor and agent stay running during installation.

Other settings remain available through Factory’s ordinary Settings controls.

## Agent tool

Check the installed `sandbox_request` tool’s advertised parameters for its request
version and fields. Use `action: "schema"` to see the available changes. This
example uses the version 2 `changes` format:

```json
{
  "action": "submit",
  "request": {
    "version": 2,
    "changes": [{
      "type": "add_destinations",
      "destinations": [{"host": "docs.python.org", "port": 443}]
    }],
    "reason": "Read the API documentation needed for this task."
  }
}
```

Use `{"action":"status"}` to check the current result, or
`{"action":"cancel","id":"REQUEST_ID"}` to cancel a pending request.
Submitting the same request again while pending or applying returns its existing ID.

To request Web Search, include this change with a reason explaining the task:

```json
{"type":"set_web_search_enabled","enabled":true}
```

For Pi, the request uses the sandbox’s configured search provider; provider setup
and credentials remain in Factory. Opening a search result still follows the
sandbox’s network rules.

To request packages, include this change in the same `changes` list, with a reason
that explains why the task needs it:

```json
{"type":"install_system_packages","packages":["jq","poppler-utils"]}
```

Use package names only. Commands, version constraints, options, URLs and local
package files are not accepted. A request can combine additional destinations,
Web Search and package installation. Factory shows every change under its own
heading for one approval. For example, an agent can request access to a package
repository and the packages it needs together.

Factory validates all changes before starting. Settings are applied before
package installation, so the installation uses the approved network rules.
If a later step fails, the result identifies completed and remaining steps;
completed settings remain applied. Review the remaining work before retrying.

The tool works with the browser disabled. Call it directly; ordinary shell tools
inside Pi’s inner sandbox cannot connect to the request socket. The installed
`sandbox-request` command offers `schema`, `submit --stdin`, `status [ID]` and
`cancel ID` from a workspace terminal.

For an older built-in sandbox, review **Container updates…** to install the managed
connection. Custom profiles need a compatible Factory base image containing the
request helper. An unavailable request service leaves the editor and agent running.

### Scratch VM requests

Read `scratch.revision` from `{"action":"status"}` and replace `REVISION` below.
Submit one change per request. A pending scratch VM request expires after an hour.

```json
{"action":"submit","request":{"version":2,"changes":[
  {"type":"scratch_vm","action":"create","revision":"REVISION"}
],"reason":"Test the project in Docker Compose."}}
```

Factory runs the VM on the host. Once `scratch.ready` is true, use `ssh scratch`
from the sandbox for root access to the guest. Copy files explicitly.
`stop` keeps the disk for the next `start`. Both `reset` and `delete` erase
the guest disk. An action runs without a new review only when the owner
has allowed it for this sandbox.

Use the latest revision for each subsequent change. A `scratch_network` request
supplies `internet` (true for web access through the sandbox gateway, false to turn web access off) and the
complete list of workspace TCP `ports`, within the owner's limits. A
`scratch_size` request supplies `cpus`, `memory_gib` and `disk_gib` for a stopped
VM and always requires approval. To change the limits, open **Scratch VM**
in Factory settings.

## Maintenance

`containers/dev/shared/request_contract.py` defines the public intents and schema.
`settings_requests` converts them to reviewed operations. `scratch_dispatch`
subscribes to the same receiver on delegated hosts and uses the same approval
receipt and settings worker.
To add an intent, update the contract, host translation/presentation and
`request_access.guidance`, then test its validation, exact reviewed operation, runtime effect and agent-visible result.
Rebuild the workspace and connector images together. Enrollment checks the installed
helper's schema and advertises only its supported requests, including when an older
workspace shares an updated receiver. Receiver startup checks the maintained connector
recipe and private control connection. The web and TUI reviews render the host
summaries and effects. Host settings descriptors are
separate from this finite agent API.

The receiver stores one active request and the latest result per sandbox. Host
reviews and job receipts stay in its private `settings-requests` state folder and
are excluded from settings exports. Deleting the sandbox revokes its capability;
deleting the last enrolled sandbox also removes the shared receiver and volumes
when Factory can verify ownership of every enrolled sandbox.
See [the request checks](../TESTING.md#sandbox-settings-requests).
