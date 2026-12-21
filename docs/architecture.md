# Architecture and permissions

## Files and processes

The Factory terminal app runs on your computer and manages rootless Podman
containers. The browser editor runs Pi, FrostPi, and the editor server inside the
main agent sandbox.

The folder you choose on your computer appears as `/workspace`. When Pi edits a
file there, it changes the original file on your computer.

The browser limits what editor extensions can access on your computer. File
grants and uploads can share local files with the editor. See the [browser editor
access boundaries](browser-editor.md#access-boundaries).

Each sandbox has a separate persistent home volume for Pi configuration and sessions. Stopping or recreating containers preserves that saved state. Deleting a sandbox removes its private home and editor state, but keeps the selected workspace and shared images.

Factory imposes no process/thread caps or default container memory quotas. The
editor, browser, development tools and companions share the host's available
capacity. An explicit sandbox memory setting limits the main agent sandbox.
Relay failures retry their fixed routes without stopping active editor work.
The editor supervisor continuously collects exited helper processes.

## Restricted networking

In **Restricted** mode, programs inside the main agent sandbox have no
direct external network connection. They send HTTP and HTTPS requests through the proxy
Factory puts in their environment. The proxy relays those requests to a separate
gateway container, where Squid checks the requested hostname or literal IP and
port. Exact IP rules match the request address without looking up DNS names.

Without profile services, the main agent sandbox runs with `--network=none`.
With profile services, it joins a private network shared with those profile
containers; they can communicate directly. Factory helper containers stay off
that network. Both layouts reach the external gateway through a Unix socket in
a shared volume mounted read-only. Profile containers use a proxy on their
private network that relays through a separate profile gateway applying the
same approved destinations. That gateway has no Factory credential connections.

For host-local models, the rootless Podman gateway uses pasta's host-loopback mapping. `local-model.internal:8000` reaches the host model server at port 8000. The discovery extension reads that server’s metadata and updates Pi’s model catalogue.

Updating allowed destinations restarts only the gateway. Retry interrupted requests.
Changing the network mode or host model ports recreates the sandbox and stops its
processes. **Unrestricted** mode gives the main agent sandbox ordinary bridge
networking. [Network settings](web-access.md#network-access)

## Service connectors

Each sandbox has its own grants. SSH connections use fixed destinations and a separate signing agent. AWS requests use a dedicated role session in a signing container. An installed HTTPS connector accepts named requests over a Unix socket and sends its bearer token only to the URL configured for that request. The workspace can use the granted service, read its response and change anything the grant permits.

The built-in SSH and AWS adapters own their settings and agent instructions. Their credential handling stays in the SSH and AWS services. Third-party HTTPS connectors use a JSON manifest and the shared HTTPS service. The agent receives a summary of enabled access and a path to the full list. The services enforce permissions for every workspace process. [Connector configuration and development](connectors.md)

## Inference credentials

```mermaid
flowchart LR
    PI[Pi / FrostPi / browser-editor extensions] -->|local API, placeholder token| SOCKET[Read-only Unix socket mount]
    SOCKET --> PROXY[Inference companion]
    KEYS[Private credential volume] --> PROXY
    PROXY -->|HTTPS with real authentication| API[Configured provider API]
```

The host manager imports keys directly into the companion. Its fixed HTTPS routes
allow inference and required catalogue requests; it replaces client authentication,
signs Bedrock requests and streams responses without changing their protocol.
It exposes no TCP listener or credential-management HTTP API. Credentials are bound
to the configured upstream origin. Changing that origin requires credential entry.

The main agent sandbox has no mount for the credential volume or container
engine socket. Compromised agent or editor code can still make allowed inference
requests and spend quota. Provider-side budgets and permissions limit that use.
The host manager, container runtime and configured upstream service remain trusted.

Inference streams have no concurrency cap, idle cutoff or total-duration deadline.
Client cancellation closes the upstream request; TCP keepalive detects dead peers.
Transcription uploads use a fixed, authenticated route and stream with backpressure instead of whole-body buffering; they have no additional Factory upload-size cap. Other inference uploads may contain up to 32 MiB; the companion buffers up to 64 MiB of concurrent buffered uploads, releasing each
body after forwarding it. Additional uploads wait for buffer space; cancellation
releases their reservations.

Upstream HTTP errors retain their status and explanation. Connection failures
include the underlying error code and message. Credentials are removed from both
client diagnostics and container logs. Each request has an `x-factory-request-id`
response header that matches its error log entry. Error bodies larger than 64 KiB
return a prefix marked as truncated. If a stream fails after its headers have been
sent, the proxy records the cause and closes the stream without inserting a
different protocol into it.

Read inference diagnostics with `podman logs --timestamps pi-sandbox-factory-NAME-inference`,
replacing `NAME` with the sandbox name. Use `docker logs` for a Docker sandbox.

## Native agent subscription authentication

The official Codex, Claude Code and Antigravity clients run inside the main agent
sandbox. Their native tools operate on the workspace directly. Configuration and
chat history stay in its persistent home. The clients handle their own chat and
tool protocols.

A separate credential companion stores the selected agent’s subscription sign-in
in its private home volume. The native client receives placeholder tokens and
sends HTTPS traffic through the companion over a shared Unix socket. The companion terminates TLS,
substitutes real tokens only for HTTPS requests on port 443 to the exact
credential destinations for that agent, and masks tokens in HTTP responses before
returning them to the workspace. Codex and Antigravity list these destinations in
`containers/primary/codex_network.json` and `agy_network.json`. Claude’s API and OAuth
routes are defined in `claude_auth_proxy.py`. The companions handle copied host
sign-ins, OAuth started through Factory and token refresh.

The destination lists also allow native service traffic, including feature settings
and provider assets. Allowing transport to a domain does not grant it account tokens.
Codex’s cloud portal uses a separate HTTP/2 CONNECT relay inside the companion;
it replaces recognized authorization placeholders and forwards tunnel data
without interpreting SSH or Codex messages.

The companion's private CA key and real account tokens have no workspace mount.
Only its public CA certificate and proxy socket are shared. Workspace processes
can use the subscription through this connection; protecting the tokens does
not prevent permitted requests from consuming quota. Other destinations follow
the sandbox's configured network mode and gateway rules.

Claude stores its workspace placeholders in its normal credentials file.
Antigravity uses a separate workspace Secret Service containing placeholders;
the companion’s keyring and D-Bus socket are not mounted into the workspace.
A compromised extension can use the permitted subscription service but cannot
read or overwrite the real sign-in through these workspace stores.

Antigravity’s native chat runs on a separate authenticated browser origin.
Factory lets the owning VS Code window embed it and forwards the native
chat APIs, attachments and tool messages unchanged.

## Commands, approval and skills

```mermaid
flowchart TD
    TASK[Pi chooses a shell command] --> INNER[Run in the inner command sandbox]
    INNER -->|allowed| RESULT[Return command output]
    INNER -->|needs broader access| REQUEST[Request exact command with justification]
    REQUEST --> REVIEW[Configured automatic reviewer or human approval]
    REVIEW -->|approved| EXEC[Run inside the main agent sandbox]
    REVIEW -->|denied| STOP[Do not execute]
    EXEC --> RESULT
```

By default, the current Pi model reviews commands that exceed the inner sandbox’s
permissions. [Approval modes](approvals.md) also support human review or refusing
elevation. An approved command keeps the main agent sandbox’s user, mounts
and network rules.

The inner sandbox restricts shell commands. Pi and its extensions run outside it,
inside the main agent sandbox. Disabling it leaves the outer container and
network restrictions in place.

Skills supply task instructions. Extensions add capabilities such as model discovery, questions and scheduled prompts. The shared Pi goal extension is available in both clients. Browser support and subagents are optional. Scheduled prompts run only while their originating Pi session is open.

## Packages

Factory's development, agent and credential-service images use Debian 13
(Trixie). Base tags explicitly name Trixie; the inference and HTTPS connector
bases also pin an immutable image manifest. Existing sandboxes retain their saved
image until you update them. Workspace images provide Python 3.13; the host application's
Python requirement remains 3.10 or newer.

The host registry stores exported Git revisions. Each sandbox copies its selected
profile and providers into its own immutable build inputs. Installing or updating
a registry entry does not change a running sandbox. Rebuilding applies updates
only after the new image builds successfully.

A profile adds tools and Pi resources. A provider adds a small adapter run inside
the main agent sandbox, plus optional Pi extensions and skills. Both Pi and
FrostPi use the private home catalogue. A shared lock serializes model updates;
credentials enter through stdin and are never included in image layers.

## Browser access

Betterwright is enabled by default for new sandboxes. Browser support uses one
headful Chromium and private TigerVNC display per session inside the main agent
sandbox. noVNC shows the same native browser
window controlled by the agent, including tabs and popup windows. X11 TCP and
RFB TCP listeners are disabled; display access uses a private authority cookie
and the RFB and WebSocket bridge use owner-only Unix sockets.

A host Python process relays authenticated viewer requests through a fixed
container helper; it has no arbitrary destination or command interface. The
helper validates the owned private profile, live Chromium endpoint and socket.
The host caches the bundled noVNC client once, and Node's maintained `ws` transport
bridges its connection to the private display. Clipboard transfers require user
action and native password saving is disabled. Older immutable images retain
their existing DevTools viewer until updated.

Each viewer uses its own loopback address. Host cookies and authorization headers
are never forwarded.
Opening the sandbox repairs a stopped viewer; stopping the container ends it.
The viewer key rotates on restart. Session links are capabilities, visible in
chat history. Sessions share the container Unix user, so their identifiers prevent
accidental mix-ups rather than providing isolation against malicious container code.
The viewer trusts the client and DevTools frontend supplied by the installed browser image.

## Browser settings controls

The browser toolbar runs in a host process with a separate origin and lifetime
from the editor. It authorizes one sandbox using an in-memory bearer exchanged
through a one-use link. The browser keeps it in session storage bound to its
own top-level window; editor-opened popups cannot reuse inherited storage.
Requests require the exact Host, Origin and bearer. Editor cookies and messages
cannot authorize a change. Explicitly stopping the editor stops its toolbar;
container replacement leaves the toolbar and accepted job running.

`settings_controls.py` declares labels, field types, choices and agent relevance.
The browser renders these descriptors; `show --section controls` exposes the
same catalogue. `prepare()` translates a form into existing CLI inputs while
preserving unrelated saved options. Preview and execution use shared operations,
with a revision check under the lifecycle lock. The browser handler accepts a
review identifier, never an arbitrary command or sandbox name. The profile
adapter validates the editable-folder destination through the same rules as
`profile-fork`; `profile-review` and `profile-apply` retain their frozen-file
and sandbox-settings revision checks.

To expose an existing setting, add a `Field` to its group and remove its entry
from the dedicated-workflow list. The completeness test requires every new
option to be exposed or assigned to an existing specialised form. Put validation
and runtime effects in the shared operation, reuse labels and choices in the
TUI, and test the permitted case, rejected input and failure/retry. A new
operation needs a named CLI route and an explicit adapter; do not add browser-only
execution logic. Credentials and additional host mounts retain their dedicated forms.
The shared browser renderer handles field layout, help, drafts and review; add
a navigation icon in `panel.js` for a new group. Keep profile consequences in
`profile_edit.py` so the CLI-backed browser and TUI use the same explanation.

Connectors are a catalogue-driven group: `connector_controls.py` discovers installed
manifests and dispatches built-ins through `connectors.ADAPTERS`. External HTTPS
connectors share one request-selection form. Built-in adapters describe fields,
optional conditional fields and editable rows; the browser contains no service list.
Previews bind the displayed manifest and grants, then use the existing CLI update
plan. A newer installed manifest cannot silently change an existing sandbox's grants.
