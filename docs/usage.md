# Usage

Use Factory to create, open, and manage sandboxes. If you choose Pi, start with
**Default Developer Sandbox** for FrostPi, goal tools, and document tools.
For a different Pi setup, pick **Custom profile…** or install a profile from
**Library…**. [Create a sandbox](../README.md#create-a-sandbox)

## Simple setup

**New sandbox** starts in Simple mode in both managers. Give the project a name,
check the proposed folder and choose a model connection or sign-in. Factory
creates missing folders only when you create the sandbox. An existing workspace
is writable. For additional read-only folders, use **Expert**.

For a local model, enter up to eight individual ports separated by commas and choose
**Find models**. Factory asks those servers for model information on this
computer. Select the model and port you want. Only that server is granted,
and the sandbox may be able to use other models it serves. If a key is required,
set it for that server and choose the model after startup. If Factory cannot
confirm a selection, use **Choose a model** in the running sandbox’s row.

Hosted providers and managed plugins can offer several models through one
connection. In the web manager, select **Choose a model**, pick a chat model,
then **Review model choice** and **Apply model operation**. Return to
**Sandboxes** and select **Open**. In the terminal, select **Choose a model**
and save the model in the picker. You can change it later under **Models**.

Choose either website list, both or neither. **News & reference** starts
checked. Clear it to give an agent access to developer sites alone.

| Access | What the agent can reach |
| --- | --- |
| Neither list | Required model or sign-in services only. No additional websites or optional search. |
| News & reference | Press, reference and science sites. |
| Developer sites | Docker Hub, GitHub, Python, npm, Rust and Read the Docs. |
| Both lists | All categories in News & reference and Developer sites. |

Inspect the included categories to search the current local lists. A leading dot
includes subdomains. Lists can refresh at creation. Allowed sites can receive
uploads. Open **Compare network modes** under Website access or Network mode.

- **Restricted** uses the lists you select and any additional allowed destinations.
- **All public websites** allows public HTTP on port 80 and HTTPS on port 443
  through the gateway. Private services and other ports still require explicit
  destinations. Sites can receive uploads. Category choices are inactive until
  you switch back to Restricted.
- **Unrestricted** also permits direct connections to reachable local services.
  Simple setup asks for confirmation before removing the restrictions.

The two gateway modes block direct internet connections, including SSH,
database clients and UDP. Apps that ignore the proxy cannot reach the internet.
Activity records destinations through the main gateway. HTTPS contents are private,
and a tunnel may carry other protocols. Direct traffic in Unrestricted mode is
invisible to Activity. Container isolation, managed credentials and configured
command approvals still apply in all three modes.

Hosted model services can receive prompts and relevant file content even with
website access set to model connections only.

For Pi and Hermes, optional search sends queries to Exa. This does not grant
direct access to the sites in the results. OpenCode manages its own search within
the network rules. Pi starts with automatic review. Choose interactive review or
manual approval if you want to participate in decisions. Other agents show their
own approval behaviour.

On Linux, **Access → Scratch VM** lets the agent request a separate machine
with root access and Docker Compose. Factory asks you before each VM action
by default. You can let it handle create, start and stop requests automatically
and turn off web access for the VM independently. For sizes, workspace ports
and individual permissions, use **Expert → Resources & environment**.
[Set up the host and manage the VM](scratch-vm.md).

**Use saved setup…** suggests the agent, local ports, website lists and approval
setting from a compatible restricted sandbox. Pick a fresh workspace and confirm
the model or sign-in, then check Review. Credentials, extra folders, search,
custom destinations, VM permissions and other grants are excluded. Use [Copy settings](#copy-a-setup-to-a-new-sandbox)
for the full configuration. Choose **Expert** from the start to use workstation
defaults. When a draft has advanced choices Simple cannot represent, keep
editing in Expert.

## Choose a coding agent

Under **New sandbox**, select Pi, Hermes, OpenCode, Codex, Claude Code or
Antigravity. To work with another agent later, create a separate sandbox.

For Pi, choose a profile and connect a model. Codex, Claude Code and Antigravity
use your subscription sign-in. Simple starts with a separate login. In Expert, **Copy sign-in from this computer**
is selected by default where supported. To start a fresh login, choose **Sign in inside the sandbox**.
For Antigravity, use personal Google OAuth. Enterprise login, Application Default
Credentials (ADC) and API keys are outside this sign-in flow.

The agent and its tools run in the **Main agent sandbox**. A separate container keeps the
real sign-in and uses it only for the provider’s approved endpoints.
[How Factory protects the sign-in](architecture.md#native-agent-subscription-authentication)

The selected workspace is trusted automatically in the coding agent and browser editor. Pi can load its project settings, skills and extensions. Existing explicit trust decisions are preserved. Command approvals, folder permissions and network rules still apply. Project permission files cannot override Factory's rules.

Under **Review sandbox → Connectors**, choose a service to give the workspace access. Open **SSH & Git…** to set the Git commit author, add SSH destinations or configure repository access. Open **AWS…** to select an access profile. You can edit the same choices later in **Settings → Connectors**. [Connector setup](connectors.md)

If the name is already used by containers or volumes, Factory lists the conflicts
before starting creation. Go back to choose another name, or confirm removal of
the listed containers and, separately, any listed volumes. Deleting a volume
permanently removes the files it holds, which can include sign-ins and saved chats.
To keep a copy with Podman, cancel and run
`podman volume export VOLUME --output VOLUME.tar`. Replace `VOLUME` with the
listed volume name.

### OpenCode

Choose **OpenCode** and the **base** profile. Enter your **Local model ports**
or add a provider under **Model Providers**. Select **Open** to start OpenCode
Web on this computer. The first build downloads the OpenCode release for your
container architecture. Factory checks its SHA-256 before installation.

Use the Factory toolbar to change sandbox settings and review requests for
destinations, packages or GPU access. OpenCode asks about shell commands and
edits in the conversation. Approving a command leaves Factory’s network and
mount rules in place.

**Browser tools** is on by default. Ask OpenCode to open a page and share the
live browser link. Open the link on this computer to see and control the same
Chromium tab inside the sandbox. Keep the link private. The sandbox’s network
rules still apply. To turn this off, clear **Settings → Browser → Enable the
browser**.

Choose **Settings → Editor → OpenCode CLI** to open the same workspace in your
terminal. From a terminal, use `ai-sandbox-factory open NAME --editor cli`
for one session. Web and CLI use the sandbox’s private OpenCode home.

In OpenCode Web, press **Ctrl+,** and open **Preferences → Auto-accept permissions**.
In the CLI, enter `/settings` and search for **Permissions**. Leave prompting on
to review commands and edits, or use **Allow always** for a recurring action.
Auto-accept answers ordinary OpenCode prompts, including shell commands.
Changes to the sandbox still require approval in Factory.

Ask OpenCode to check the current sandbox settings or request missing access.
It can read `/opt/sandbox/context.md` through `factory_sandbox_context` and submit
a change with `factory_sandbox_request`. For web search, select a provider when
OpenCode asks. With Restricted networking, approve the selected service
(for example, `mcp.exa.ai:443` for Exa). Opening a search result may require
separate access to the page’s host.

### Hermes

Choose **Hermes** and the **base** profile. In **Model Providers**, enter a local
chat server port or connect a provider. Factory routes chat requests through
its inference companion. Choose the default model under **Models**. Stop and
reopen the Webapp after changing the default to reload the connection.

Simple setup connects only the server you select. To connect multiple local chat
servers, enter their ports together under **Local model ports** in Expert setup
or Settings, for example `8000,8080`. Choose the default in Factory. In the Hermes model picker, look for
**Local 8000** and **Local 8080**. Each lists the models from that port. A
provider you already named for the same endpoint keeps its name. Reopen Hermes
after refreshing the local model list.

Factory hides Nous Portal models in Hermes by default. To show them, set
`model_catalog.excluded_providers` to an empty list in your Hermes
`config.yaml`, or leave out `nous` if you already exclude other providers.
Reopen Hermes to apply the change.

On supported rootless Podman hosts, **Open** launches the Hermes Webapp on this
computer. Use **Editor → Hermes CLI** for a terminal session. Both use the
sandbox’s private Hermes home. See [Voice input and output](voice-input.md) for dictation and **Read aloud**.

For an interactive demo in the Hermes Webapp, ask for a self-contained HTML
file in the preview pane. JavaScript in the file can handle interactions locally.
For a site that needs a running server, ask Hermes to test it in its own browser
and show a screenshot. In a browser or mobile app, `localhost` points to your
device. Connecting to Hermes does not publish servers running inside the sandbox
or its [Scratch VM](scratch-vm.md#preview-a-website).

Hermes keeps memory, searchable chat history, skills and preferences in its
private home. By default Hermes runs its own terminal, file tools and headless
Chromium inside the container. On Podman, Chromium uses the same flags as
in the Hermes Docker image, including `--no-sandbox`. The container provides
process isolation. Hermes can read files accessible to the
container user, including credentials in mounted folders. Only mount folders
you intend to share. Read-only mounts prevent writes but still allow reads.
Review requests for additional folders and network access in Factory.

Under **Network and Web Search**, enable **Web Search**. Exa works without a
key or with your own API key. To use Brave as a backup, keep Exa, choose
**Add provider → Brave Search**, enter your Brave API key and select
**Automatic fallback**. Hermes tries Exa, Brave Search and Tavily in that
order, skipping unconfigured providers. A failed or empty search tries the
next provider. Each new query starts with the first provider again.

Choose **Only Exa**, **Only Brave Search** or **Only Tavily** to keep queries
with one service. **Read pages with the search provider** sends page URLs
to Exa or Tavily for extraction. Fallback sends only the URLs still missing.
Brave Search supplies search results only.

Hermes allows up to 10 web searches per user turn by default. Each search
in a batch counts separately. At the limit Hermes gets a chance to answer from
its results and ask whether to continue. Reply to start a fresh turn. An explicit
Hermes `tool_loop_guardrails.loop_caps.max_web_searches` setting takes precedence.

Save keys in Factory’s Web Search defaults to reuse them in new sandboxes.
Factory keeps managed keys in the credential companion. A sandbox copy includes
keys only when you select that option. Reopen Hermes after changing providers.

#### Local images in Hermes

In **New sandbox → Expert**, expand **Image generation** under **Models**. For an existing
Hermes sandbox, look under **Model Providers** in Settings. Turn on the switch
and enter the port of a local
OpenAI-compatible image server, then choose **Find image models** or type its
model ID. Discovery lists models advertising text input and image output.
Editing also requires support for `/v1/images/edits` on that server.

```sh
ai-sandbox-factory models images --port 8093
ai-sandbox-factory update my-hermes --hermes-images 8093 MODEL_ID
ai-sandbox-factory update my-hermes --no-hermes-images
```

You can also pass `--hermes-images PORT MODEL_ID` to `create`. Leave image-only
ports out of Local model ports. Turning this setting off removes the managed
image routes and leaves the chat model and photo input unchanged.

#### Hosted connectors in Hermes

**Allow Nous-hosted connectors** is off by default. In **New sandbox → Expert** or **Settings**,
open **Network and Web Search** to opt in to connections managed by Nous, such
as Gmail sign-in. Locally configured MCP servers work independently. Turning
this off blocks hosted connector use in Hermes. Revoke any previous grants
with the service separately.

Use `--hermes-hosted-connectors` or `--no-hermes-hosted-connectors` with
`create` or `update`. For example, run
`ai-sandbox-factory update my-hermes --no-hermes-hosted-connectors`.
Existing sandboxes need a workspace image that supports this setting.

#### Hermes Mobile on a private tailnet

In **New sandbox → Expert** or **Settings**, open **Editor → Hermes Mobile** on a rootless
Podman host. Enable the gateway and choose a free localhost port (default
`9120`). Keep a separate port for each sandbox. You can still choose the
terminal as your usual client.

For the CLI, add `--hermes-mobile-port 9120` to **create**, or change the saved
editor settings for a sandbox named `hermes`:

```sh
printf '%s\n' '{"hermes_mobile":true,"hermes_mobile_port":"9120"}' |
  ai-sandbox-factory editor set hermes --settings-file -
ai-sandbox-factory up hermes
```

Saving editor settings closes a running Webapp and interrupts its active reply.
Finish any work first. A new gateway stays private until you configure sign-in.

1. Choose a working chat model. Connect your phone and the computer running
   Factory to the same tailnet.
2. On the computer, check `tailscale serve status`. Use a free HTTPS address.
   The example below assumes the machine's port 443 is unused. Find its full
   DNS name in Tailscale. Enabling HTTPS publishes the hostname in certificate
   transparency logs. Keep access limited to your devices through tailnet policy.
3. Stop the editor with `ai-sandbox-factory browser-editor hermes --stop`.
   Choose one sign-in method below and substitute your own HTTPS hostname.
   This login protects access to your chats and tools. It is independent of
   your model provider.

   **Nous Portal** is the recommended method. In restricted mode, allow
   `portal.nousresearch.com:443` for sign-in.

   ```sh
   podman exec -it pi-sandbox-factory-hermes hermes auth add nous
   podman exec -it pi-sandbox-factory-hermes hermes webapp register --public-url https://machine.example.ts.net
   ```

   **Local password** is an alternative for an isolated private network.
   Restrict the tailnet route to your devices. Choose a strong, unique
   password at the hidden prompt. This method needs no Nous account.

   ```sh
   podman exec -it pi-sandbox-factory-hermes hermes webapp password --username mobile
   podman exec pi-sandbox-factory-hermes hermes config set webapp.enabled true
   podman exec pi-sandbox-factory-hermes hermes config set webapp.public_url https://machine.example.ts.net
   ```

   Start the configured gateway with `ai-sandbox-factory up hermes`.

4. Once the gateway is running, use `tailscale serve 9120` in a separate
   terminal. Keep it running while connected. Use Serve only, never Funnel or a
   public port forward. Forward only the Hermes Mobile port. The Factory manager,
   approval controls and model endpoints should stay private.
5. In **Hermes Mobile**, select **Connect to a Self-Hosted Server → Direct**.
   Enter the same HTTPS URL without `:9120`. Sign in with the method you configured.
   On the computer, **Open** now displays a link to the signed-in Webapp in
   another tab. Keep the Factory tab for approval requests.

Stop Serve with Ctrl+C before stopping the sandbox or changing the port.
Otherwise another process could reuse the forwarded address. Starting the
sandbox or opening its Webapp brings the configured gateway back. Stopping
the Webapp or sandbox closes the listener. To return to local use, turn off
**Hermes Mobile** and reopen the Webapp. The saved registration stays in your
Hermes home. Configuration copies leave mobile access off.

See [Hermes Mobile](https://hermesagent.com/docs/user-guide/mobile) and
[Tailscale Serve](https://tailscale.com/kb/1312/serve) for account and HTTPS setup.

#### Install skills and plugins

In restricted mode, open **Network and Web Search → Allowed destinations →
Website categories → Hermes**. Select **Hermes Marketplace** for GitHub downloads
or **ClawHub** for ClawHub skills. You can select both. Apply the changes and
install the item in Hermes. [Hosts each choice allows](web-access.md#website-categories)

#### Connect a chat bot

In the terminal manager, open the sandbox’s **Settings** and select **Connect
Telegram, Slack or Discord…**. Use a dedicated bot. The selected sender can
give Hermes tasks with the same workspace access as a local conversation.

- **Telegram** — Use the BotFather token, disconnect any webhook and enter your
  numeric user ID. Send the bot a private text message.
- **Slack** — Enable Socket Mode, subscribe to `app_mention`, grant the bot
  `app_mentions:read` and `chat:write`, and invite it to the channel. Enter the
  workspace, channel and user IDs, bot token and app token with `connections:write`.
- **Discord** — Invite the bot with permission to view the channel, read message
  history and send messages. Enter the server, channel and user IDs and bot token.

Start a Slack or Discord message with a mention of the bot. Keep the terminal
open while connected. Press Ctrl+C to disconnect. The listener runs on the
host and prompts for tokens each time. It needs no inbound port or sandbox
network rule. After an interruption, check the saved conversation before
resending a message.


## Open a sandbox

Choose **Open** on the dashboard. OpenCode and Hermes open their own web apps by default on supported hosts. Pi, Codex, Claude Code and Antigravity open a browser editor with a chat panel beside your files.

Use **Actions… → Open with…** to pick a different client for this launch. During creation,
expand **Editor** to choose the browser editor or the selected agent's CLI.
Clear the checkbox for opening your selected client if you want to open it yourself later.
For an existing sandbox, **Settings → Editor** lets you change the default client.
OpenCode Web and the Hermes Webapp run locally. Other browser editors also offer address, port and password settings.

Pi CLI opens in your current terminal. Exit Pi to return to Factory. Pi CLI and
FrostPi use the same files, model settings, and saved chats, so you can open
either client. They start in the folder you chose under **Settings → Folders**.
[Editor setup and access](browser-editor.md)

While Pi is working in FrostPi, choose **Queue** to save a follow-up. In
**Pending**, edit, move or remove it, or choose **Steer** to guide the current
run. After you stop a run, choose **Send now** to send one interrupted message.
Check the chat first if delivery was uncertain.

FrostPi sends queued messages one at a time. To use Pi’s native batching or an
extension that reads Pi’s queue, turn off `frostpi.composer.editableQueue` in
the editor settings.

Pi uses your first prompt to name a new chat. It asks the current model for a
short title and falls back to the first few words if the request fails. The
title appears in both clients. Use `/name` in Pi or **Rename** in FrostPi to set
it yourself.

## Copy a setup to a new sandbox

Choose **Create from existing…** beside **New sandbox**. Pick the sandbox whose settings to
reuse, then choose the coding agent and a new name. The workspace is filled in
from the source sandbox. Keep it or choose another folder. Review the profile, model providers,
network rules, features, and advisors before creating it. Factory includes the
source’s added skills. Clear any you don’t need under **Skills**.
Open **More information…** in the copy dialog for profile, application-data and
sign-in details.

You can choose Pi, Codex, Claude Code or Antigravity. When switching from Pi
to another agent, the new sandbox uses that agent’s sign-in flow. Choose a profile
that supports the selected coding agent. If the source profile is incompatible,
Factory selects Default Developer Sandbox; you can choose another compatible
profile. Shared choices such as folders, network rules, memory and added skills
are carried over, along with Git identity, browser and editor choices, and a custom
system prompt. Agent-specific settings use the selected agent’s defaults.
The approval choice also carries over between Codex, Claude Code and Antigravity.

Select **Include Web Search API keys** to copy
those keys from a running source. This option appears only when the source has
saved Web Search keys. Model and advisor credentials are not copied;
configure them on **Review sandbox**. The new sandbox has its own package copies. It starts with fresh chats,
browser sessions and SSH credentials. Hosted model connections and connectors
are not copied; set them up again under **Model Providers** and **Connectors**.
The starting folder resets to the workspace root. Select any
environment file or Pi configuration folder you want to use again.

Application data, such as databases, is not copied. Each profile service
initializes new data; Developer + PostgreSQL starts with an empty database.
Project files are not copied. Choosing the same workspace folder lets both
sandboxes edit the same host files.

## Stop, inspect, or delete a sandbox

Right-click a sandbox row to open its actions. You can also select the row and
press **A**, press **Shift+F10**, or choose **Actions…**. The menu includes
opening, settings, and controls to start, stop, update, or delete the sandbox.
Choose **Troubleshooting… → Containers…** to see what each container does
and whether it’s running. **Esc** returns from a submenu to Actions.

Choose **CLI commands…** beside Create or Apply to copy or save the equivalent
commands without applying the form. The same view is available after a job
completes. **Actions… → CLI commands…** prepares commands for a new sandbox
using the selected sandbox's saved setup. [Command recipes](cli.md#get-commands-from-the-tui)

**Main agent sandbox** identifies the container with your project files, shell
and development tools. Additional profile services and credential containers are
listed separately. The same name appears on **Container profile…** and in the
agent’s sandbox instructions.

Press **D** on the dashboard to change the defaults for new Expert sandboxes.

Closing Factory or the editor leaves the sandbox running. Deleting it removes
its containers, private home, saved chats, and editor settings. Your workspace
folder stays on your computer.

## Back up and restore chats

Choose **Actions… → Chat history… → Export chat history…** to save all chats from a sandbox
to a ZIP file on this computer. You can also export from the delete dialog
before deciding whether to delete the sandbox.

- **Codex, Claude Code and Antigravity.** Stop the source sandbox before
  exporting. To restore, create a sandbox with the same agent and starting
  folder. Turn off the option to open the agent when the sandbox is ready.
  Once it has started, stop it and choose **Actions… → Chat history… → Import chat history…**.
  Select the ZIP, then open the sandbox and choose a chat from the agent’s
  history. Antigravity keeps its terminal and browser histories in separate
  stores, and the backup includes both.
- **Pi and FrostPi.** Export preserves chat branches. To restore, select a ZIP
  backup or a Pi `.jsonl` file. Factory adds chats to the destination’s starting
  folder and skips chats it already has. Use **Resume session** in FrostPi or
  `/resume` in Pi to open them.

Use the same project checkout if you want the restored chat to find the files it
worked on. The ZIP contains chat history, including any text or file contents
recorded in the conversation. Store it privately. Workspace files, sandbox
settings and stored sign-ins stay outside the backup.

### Continue a chat with another agent

Stop the source and destination sandboxes. On the source sandbox, choose
**Actions… → Chat history… → Continue in another sandbox…**. Select the chat and destination,
then choose **Preview copy**. Review any content the destination cannot keep
before choosing **Create copy**. Open the destination and select the new chat
from its history.

This uses the local [`session-migrate`](https://github.com/xhluca/session-migrate) converter. The preview lists conversion
warnings and omitted content. The destination uses its own agent settings,
tools and sign-in. If it uses another project folder, earlier file paths and
edits may be absent.

The first copy builds the converter image and needs an internet connection to
download its software. Conversion runs locally without network access.

![Previewing a chat copy from Claude Code to Pi](chat-copy.png)

Pi, Codex and Claude Code can receive copied conversations. Antigravity's
current version cannot receive converted chats through `session-migrate`.
Its source chats are offered when the converter can read them. If it rejects
a chat's format, Factory shows the reason alongside the list of chats.

## Recover from a failed creation

Factory reports missing host dependencies at startup. The first build downloads
Pi, FrostPi and their dependencies. If creation fails, use
**Retry creation** to keep your settings or **Edit configuration** to edit
them. If cleanup fails, select the failed sandbox and choose **Actions… →
Delete sandbox…**.

**Cancel creation** removes that attempt’s containers, private volumes and
saved settings. Cancellation and failure cleanup keep your project files and
the build cache.

## Work while a job runs

Creation, rebuilds, settings updates, chat transfers, and other long operations
run as jobs. Press **Esc** or choose **Hide details** to leave the output view and
work on another sandbox. A new sandbox shows **Creating** in the list. Its
**View job** button shows the current step and total when available, such as
**View job (4/6)**. Choose it to reopen the details. The **Jobs…** button counts
running jobs. Choose it or press **J** to see running and finished jobs and their output.
Builds that share image layers take turns.

![A creating sandbox with the View job button showing step 4 of 6](jobs.png)

Factory keeps running while jobs are active. Wait for them or cancel the jobs that
offer cancellation before quitting. Closing the terminal can interrupt a job, and
reopening Factory starts a new job list. If the sandbox list shows **Creation
interrupted**, choose **Actions… → Delete sandbox…** before trying again. Factory
keeps your host workspace.

A count such as **Step 4 of 6 · Build sandbox images** identifies the step running
now. Its duration depends on the work, such as whether the images are cached.

If you stay on a creation job, Factory can open the model picker or the editor
you selected when setup finishes. If you return to the dashboard while creation
runs, select **Choose a model** beside the sandbox when that choice is ready.
You can also reopen the job to continue setup. **Open** and **Open with…**
prompt for a pending model choice before starting the client. In the picker,
**Later** keeps the choice pending and **Skip** keeps the current default.

## Update Factory and sandboxes

### Before upgrading Factory

- On the web, choose **Release notes** beside the new version.
- On the terminal dashboard, choose **Notes**.
- On the command line, run `ai-sandbox-factory self-update --notes`.

**All releases**
includes versions you skipped. **Compare versions** opens the code changes
between published versions. If a release page is still being published,
use this guide and check the [release history](https://github.com/kyuz0/ai-sandbox-factory/releases)
again later.

### Upgrade Factory

- For a pipx installation, run `pipx upgrade ai-sandbox-factory`.
- For a Git checkout, run `git pull --ff-only` and reinstall the package.
- For a pip installation, use the same Python environment and installation
  command with `--upgrade`.

### Reopen Factory

Installing a new package version closes the web manager. Sandboxes keep running.

- Run `ai-sandbox-factory web` again with your usual options. If you’re
  upgrading from an older release or running from source, confirm the
  restart when prompted.
- If you use the terminal dashboard, reopen it after upgrading.

Find **Updates and releases** below the sandbox list or press **F1** on the
terminal dashboard.

### Update sandbox containers

The web and terminal dashboards show **Review across all sandboxes** only
when Factory finds container updates or can’t check a sandbox.
Choose **Refresh** to check again.
The review covers all saved sandboxes, including custom profiles, regardless
of the dashboard filter. Select which sandboxes should receive Factory-managed
containers. Workspaces, profile services and databases stay in place.

For a workspace or an individual sandbox, check **Container updates** or run `ai-sandbox-factory list --updates`.
Review the affected components and interruptions before applying anything.
For example, `ai-sandbox-factory update-containers dev --preview` shows
the plan for `dev`. See [container updates](image-builds.md#container-updates)
for custom profiles and builds Factory cannot compare.

**Optional on Linux** — To give an agent a private VM with Docker, run
`ai-sandbox-factory scratch doctor` on the Factory host. Save your work
before [enabling Scratch VM](scratch-vm.md#enable-scratch-vm) on an existing
sandbox. Factory replaces its main container and interrupts running tasks.
If you leave Scratch off, no setup is needed.

**Activity on existing sandboxes.** To record new connections and see
permission history, review updates for older gateways and request services.
Earlier connections cannot be recovered. **Unrestricted** direct connections
stay outside Activity. Choose **All public websites** only if you want public
web access through the gateway with direct external connections blocked.
Updating Factory does not change your network mode.

**Pi chat titles.** Apply the **Main agent sandbox** update to use the new
defaults for new chats in Pi CLI and FrostPi. Title requests ask the model to
turn thinking off and allow up to 128 output tokens. Your chat reasoning level,
existing titles and explicit title settings stay unchanged.

**Pi local models.** To pick up newly detected reasoning levels, apply the
**Main agent sandbox** update, run `/local-models refresh` in Pi and reselect
the model with `/model`. Gufo NemoChonk Nano 95B A7B offers Low, High and Max.
Custom thinking settings take precedence.

### Installation methods

`ai-sandbox-factory --version` shows the installed Factory version. With pipx,
use **Upgrade now** or `pipx upgrade ai-sandbox-factory`. If you hide the Factory
upgrade job, reopen it from **Jobs…** and choose **Restart Factory** when it finishes.

Update a Pi sandbox with **Actions… → Update sources and recreate…**. For Codex,
Claude, and Antigravity, choose **Rebuild sandbox…**. Use **Cancel update** while
Factory prepares the image to keep the current sandbox as it is. Once Factory
begins applying the update, let it finish, then reopen the editor to resume your
saved chat.

Updated images use Debian 13 and Python 3.13. If your project contains a virtual
environment created with Python 3.11, recreate that environment from your project's
dependency files after updating the sandbox. Your project files and saved chats remain.

For a sandbox that still uses Pendant, open **Alerts → Update to FrostPi…**
when you’re ready to switch.

### Upgrade from Pi Sandbox Factory

Existing installations can use **Upgrade now** or `pipx upgrade pi-sandbox-factory`.
Then run `pi-sandbox-factory` and press Enter to install AI Sandbox Factory. After
migration, use `ai-sandbox-factory` and `pipx upgrade ai-sandbox-factory`.

The migration launcher moves the default settings, saved sandbox state, chat backups
and cache into sibling folders named `ai-sandbox-factory`. It leaves compatibility
links at the old paths so existing snapshots, container mounts and editor connections
keep working. Project files and custom `--state-dir` locations are not moved.
Containers, volumes and credential-service identifiers retain their existing names.

If the new application is already installed, the launcher reuses it. The old command
forwards all arguments to the new application. With pip, both packages use the same
Python environment; with pipx, each has its own environment. You can remove the old
launcher with `pipx uninstall pi-sandbox-factory` when you no longer need that command.

For unattended migration, pass `--yes` to the old command. Otherwise, a first launch
without a terminal reports how to confirm and exits. Migration can reuse an empty
destination created by the new app. If both cache folders exist, it keeps both.
If a destination already contains settings or other saved data, migration stops
and shows both paths so you can resolve the conflict.

## Change approval and sandbox settings

Factory includes the sandbox settings and guidance when a conversation starts.
After settings change, the agent receives a short notice identifying the changed
settings. The initial instructions tell the agent to expect notices beginning
“Sandbox update: current Factory settings.” on later turns, and that it can ask
the user to change settings when needed. These notices replace older Factory
settings; project instructions remain in effect.
Each notice lists all configuration changes and says Factory updated the reference
file. The agent can consult it if it needs the full current configuration.
When a native client starts or resumes a conversation, it first receives the
current settings. Later notices list only changed settings.

Inside the sandbox, `/opt/sandbox/context.md` is the read-only reference for its
current configuration, full guidance and examples. Factory updates it after
changes are successfully applied. Agents can read it whenever they need to
review the configuration; it contains no Factory-managed sign-in secrets.

When an update or rebuild replaces the main agent sandbox, Factory restarts an
open browser editor at the same address, with its saved connection settings.
Refresh the existing browser tab to reconnect. If replacement fails, Factory
restores the previous sandbox and browser editor. A stopped sandbox stays stopped;
an editor that was closed stays closed.

| Settings you change | When they apply | What to do afterwards |
| --- | --- | --- |
| Approvals for Codex, Claude Code or Antigravity | Save keeps current work running. The selected mode applies when you next start the sandbox. | Restart the sandbox when ready. |
| Approvals & sandbox, Pi features, Document search, Skills, Web Search, Communications, Local models & provider plugins, Resources & environment, or Network mode | Apply builds the image, then recreates the sandbox and stops active tasks, terminals and browser processes. Files and saved chats remain. | Refresh the browser editor or restart Pi CLI, then resume your saved chat. Reopen the browser viewer and sign in again if prompted. |
| Codex, Claude Code or Antigravity: Enable web search in Network and Web Search | Apply saves the choice without recreating the sandbox. | Reopen the selected agent’s CLI or reload the VS Code window. |
| Network rules: allowed hosts and website categories | Only the gateway restarts. Sandbox processes keep running. | Retry interrupted connections. |
| Folders: add/remove mounts or change write access | The sandbox is recreated. Removed host folders are not deleted. | Refresh the browser editor or restart the CLI and resume your saved chat. |
| Folders: starting directory only | The next client launch uses it. Existing terminals keep their directory. | Reopen Pi or VS Code. |
| Connectors → SSH & Git: destinations, repository setup or commit identity | Apply recreates the sandbox. Identity affects future commits; repository-local settings take precedence. | Refresh the browser editor or restart the CLI; unlock the SSH key again if needed. Import and unlock buttons themselves take effect without a client reload. |
| Connectors → AWS | Connecting AWS for the first time can require replacing the main agent sandbox. Review the listed effects before continuing. Later permission changes apply to the signer. | Refresh the browser editor or restart the CLI if the workspace restarted. [AWS setup and saved chats](aws-access.md) |
| Connectors → an installed HTTPS service | Connecting, changing allowed requests or disconnecting takes effect on a running sandbox. A stopped sandbox uses its saved selection at its next start. | Keep working in the same workspace. The agent receives the current grants on its next turn. |
| Advisors: selection, models, limits or copied sign-ins | Apply recreates the sandbox. Sign in and Check advisors operate without recreation. | Refresh the browser editor or restart the CLI after Apply; saved chats can be resumed. |
| Editor: default client and browser-editor connection | Saving stops a running browser editor. | Choose **Open** to reopen with the saved settings. |
| Model Providers: hosted connection or endpoint | Saved without recreating the main agent sandbox; active inference may be interrupted. Replacement keys apply to subsequent requests. | Reopen Pi or reload VS Code for new connections/endpoints, then select a model. Removed connections stop serving requests immediately. |
| Model Providers: default model | Used by new conversations. | Change an existing chat's model in its model selector. |
| Model Providers: provider-plugin Configure/Refresh | Updates the provider's model configuration. Preview and Status are read-only. | Reopen Pi or reload VS Code to load the refreshed catalogue. |
| Communications: Slack credentials only | The next Slack tool call reads the saved credentials. | No restart or new conversation is needed. |
| Library or workstation defaults | Library changes do not alter saved sandbox snapshots; defaults affect future sandboxes. | Select updated library skills in Settings → Skills and apply them to an existing sandbox. |

Use **Resources & environment** for the container memory limit and environment file.
**Credentials environment file** supplies variables to the main agent sandbox,
not to profile service containers. Keep this host file outside a shared profile
repository. Profile services declare their own variables and can use
[generated application passwords](profiles.md#application-credentials).

Factory gives Pi, Codex, Claude Code and Antigravity instructions about the
sandbox’s network, mounted folders and enabled features. If a task needs access
that is off, the agent can ask you to change the relevant setting and explain
why. Pi can use **Question forms** when enabled. The other agents can ask in chat.
When you continue a conversation, Factory supplies the current settings at the
next turn, including changes to the network, folders, profile and connector grants.
These replace older Factory instructions in that conversation. A setting that
requires restarting the sandbox or reopening the client still needs that step
before its tools or runtime change.

With **Unrestricted** selected, project commands use ordinary network connections.
Native clients keep their separate managed sign-in transport. Both **Restricted**
and **All public websites** require the gateway even if an app removes proxy variables. Profile services can communicate on their sandbox's private network.

Reloading tools and instructions does not rewrite earlier chat messages. Engine,
profile, workspace and seed-home choices are fixed for an existing sandbox; create
another sandbox to change them. A failed image build leaves the current runtime
in place.

For a sandbox you have already created:

1. Open `ai-sandbox-factory` on the host and select the sandbox.
2. Open **Settings → Approvals & sandbox**.
3. Set **Use inner command sandbox** and **Protect common credential files**,
   then choose **Approval mode**. **Explain** compares all four modes. Leave
   credential protection enabled unless the agent may read and change `.env`,
   private keys and similar workspace files.
4. Select **Apply and recreate**, then reopen Pi or FrostPi and resume your saved chat.

Applying these settings stops running commands and tmux sessions. Workspace files,
private configuration and saved conversations are preserved. Finish active work
before applying the change.

Factory applies these settings at creation or recreation. In either automatic
mode, `/auto-review-settings` changes the reviewer model or thinking effort for
the open chat. `/reload` restores the saved reviewer defaults for that chat.
When **Protect common credential files** is disabled, the agent can read and
write those files like other workspace files. Changing defaults on the
manager's home screen affects future sandboxes, not existing ones.

See [approval modes and shell behavior](approvals.md#configuration-and-updates).
The outer container and its network policy still apply when the inner sandbox is off.

## Install system packages

On a running sandbox, choose **Actions → Install system packages…** and enter
Debian package names separated by spaces or commas. The agent can give you the
names and explain why it needs them. Select **Install packages** and open **View
job** to see the APT output. You can keep working in other sandboxes during the
install.

Factory runs APT in the existing container. Open sessions keep running and the
agent and terminal retain their regular user permissions. Package scripts can
run as root inside the container. Some packages require Linux capabilities the
sandbox does not grant. Their APT or dpkg error appears in the job output.

APT follows the sandbox’s current network rules. If a repository is blocked in
**Restricted** mode, add its hostname and port in **Settings → Network and Web
Search → Network**, then retry. For Factory’s default Debian repositories the
host is `deb.debian.org`, usually on port `80`. Use `443` for HTTPS sources.

Packages remain available when you stop and start that container. An explicit
rebuild or another action that recreates it discards packages installed this way.

## Pi features and skills

**Pi features** shows the current settings for subagents, question forms,
scheduled prompts, conversation recall, the agent browser, and goals. Expand the
section to change them during creation or open **Settings → Pi features** for a
saved sandbox. Scheduled prompts run while their originating chat is open.

Select **Enable optional subagents** to let Pi delegate work in either the
terminal or FrostPi. Pi chooses a role for each task. An assistant can use Pi's
native tools, while a specialist can declare a smaller tool list. Background
workers can also load enabled Pi extensions. Workers share the sandbox's
workspace and load its managed permission rules.

Use **Library… → Skills → Add skills…** to import a Git repository
or local folder. GitHub folder and `SKILL.md` links are accepted too.
**Find and validate skills** lists the discovered skills and any validation errors.
Use **Search skills** to filter by name, description or folder; selections stay
checked when hidden by a search. Select several and choose **Add selected skills**. Validation
reads frontmatter and checks files without running skill code. Git sources use
host authentication; local Git folders import committed content.

During creation or in **Settings → Skills**, select any number
of library skills. **Manage skill library…** opens the Library on the Skills tab without
losing the form. Profile skills appear alongside the library selection.

Each sandbox keeps its own skill snapshots. Updating or removing a library entry
does not change saved sandboxes. To use an updated version, deselect its saved
copy and select the new library version. Applying skill changes rebuilds the
sandbox while preserving project files and private home state.

### System prompts

Save reusable extra instructions in **Library → System prompt add-ons**, then select
an add-on during creation or in **Settings → Custom system prompt add-on**. Pi adds
the instructions to its usual system prompt. **No add-on** keeps the usual prompt,
including any profile and project instructions that apply.

Each sandbox keeps an editable copy. Pi reads it at the start of each new turn,
including in open chats. If a turn is already running, send another message after
it finishes. If this setting shows an update notice, run **Actions… → Update
sources and recreate…** once.

In an open FrostPi session, choose **Session actions → Inspect session context**.
The **Prompt** tab shows the system prompt. **Tools** and **Skills** show what
the session can use. Opening the inspector leaves the chat unchanged.

## Workspace and additional folders

The project you select is available at `/workspace`. In **Folders**, you can
choose a starting subfolder, such as `apps/api`, for Pi and VS Code. Leave `.`
to open the whole project. The rest of `/workspace` remains accessible.

In any **Browse…** picker, type in **Name filter** to narrow the names in the
current folder. Check **Search subfolders** to also find matching names below it;
results show their relative paths. **Clear** restores the current folder listing.
**Show hidden items** includes dotfiles and hidden folders. Searches do not follow
folder symlinks. Unreadable locations appear under **View errors** with their full
error messages.

Press **Ctrl+F** to focus the filter, or start typing while the file list has focus.
Press **Down** to move into the matches and **Enter** to open a folder or choose a
file. **Ctrl+L** focuses the folder path. **Up** or **Backspace** from the list opens
the parent folder. Opening another folder clears the filter. **Use this folder**
confirms the folder currently shown; **Escape** cancels without changing the form.
When saving, select the destination folder and enter **File name**.

![File picker searching subfolders](file-picker.png)

Use **Add folder…** to share another host directory. It appears at
`/mnt/<folder-name>`, with a name you can edit. You can select hidden data folders
such as `~/.datasets/manuals`. Folders start read-only. Clear **Read-only** to allow
changes to the host files. Factory rejects system folders, host sign-in directories,
private sandbox state and overlapping mounts.

For an existing sandbox, open **Settings → Folders**. Changing mounts recreates
the container and interrupts running processes; its private home and host files
are retained. Changing only the starting folder takes effect the next time you
open Pi or VS Code. Removing a folder disconnects it without deleting its files.
**Create from existing…** includes the extra folders for review and resets the
starting folder to the new workspace root.

Pi and FrostPi receive the container paths and access modes through managed
context in their private `~/.pi/agent/AGENTS.md`. Project instructions remain in
place. With the inner command sandbox enabled, ordinary Bash and Pi file tools
can read the workspace and added folders without an approval prompt for the path.
They can also list `/mnt` to discover the added folders.
They can write to the workspace, folders mounted read/write, and the container's
`/tmp`. Read-only mounts stay read-only even for approved commands, and
configuration and credential files keep their usual protections.

For CLI creation, use `--working-directory apps/api` and optionally
`--folders-file folders.json`:

```json
[
  {"source": "/home/user/Documents/reference", "name": "reference", "read_only": true},
  {"source": "/home/user/Documents/reports", "name": "reports", "read_only": false}
]
```

To edit these later, pass an object containing `working_directory` and/or
`extra_folders` to `ai-sandbox-factory update NAME --settings-file settings.json`.
Additional folders require Docker Engine 25+ when using Docker.
Separately mounted filesystems nested inside an added host folder are excluded;
add each filesystem as its own folder if needed.

## Native agent web search

Codex, Claude Code and Antigravity can use their built-in search tools when
you turn on **Enable web search**. [Set up built-in search](web-access.md#native-coding-agents)

## Saved model keys

In **Model Providers**, use **Choose key…** or **Change key…** for a managed
provider, or connect a hosted service. Choose a saved key for that endpoint or
enter a new one. Select **Remember on this computer** and name the key to reuse
it in other sandboxes. Factory uses macOS Keychain or a Linux Secret Service
when available. WSL can use an available Linux Secret Service.

Each sandbox has its own active key in its inference companion. Factory checks a
replacement before assigning it. Subsequent requests use the new assignment
without recreating the main agent sandbox. Replacing or forgetting a saved
key affects the workstation picker. Other sandboxes keep their current copies
until you change or disconnect their assignments.

The workstation index stores names and endpoints. The inference companion
stores its active keys in a permission-restricted, unencrypted file in its
private volume. Pi and FrostPi connect through the inference proxy with
placeholder credentials.

## Local models

During creation or in **Settings → Model Providers → Local models & provider plugins**,
expand **Local models**, enable **Connect to models on this computer**, and enter
the server ports, such as `8000` or `8000-8002`.
Factory uses [Pi Local Model Manager](https://github.com/kyuz0/pi-local-model-manager)
to discover models and configure their context, image and thinking support in
Pi and FrostPi.

Gufo's Inkling-2-Mini supports the thinking choices from **Off** through **Max**.
**Off** selects Gufo's effort zero; the model can still produce reasoning.
[Thinking controls and overrides](https://github.com/kyuz0/pi-local-model-manager/blob/main/docs/configuration.md#thinking-controls)

If a local server requires a bearer API key, open **Local server keys…** and
choose its port. Enter a key or pick a saved key for that port. Leave the other
ports empty if their servers allow anonymous requests. Factory checks the key
with that server's `/v1/models` endpoint and supplies it for discovery and chat.
For a sandbox created before this feature, use **Actions → Update sources and
recreate…** once. Later key changes take effect on the next request.

Choose a model in FrostPi’s picker or with `/model`. After changing the running
model, use `/local-models refresh` or **Settings → Model Providers → Local models → Refresh**.

## CLI and storage

The [command-line guide](cli.md) covers creation, configuration, models, profiles,
chats and scripting without opening the TUI. For example, to use a local model
server on port 8000:

```sh
ai-sandbox-factory create example --workspace /absolute/path/to/project \
  --local-model-ports 8000 --allow-domain local-model.internal:8000 --start
ai-sandbox-factory open example
```

Saved state lives in `~/.local/state/ai-sandbox-factory`. Pass `--state-dir PATH`
before the command for a separate inventory. TUI defaults live in
`~/.config/ai-sandbox-factory/cockpit.json` (or under `XDG_CONFIG_HOME`).

### Package downloads and website categories

Node.js and npm are already installed. Yarn and pnpm can use the same npm registry.
Allow package registries and download hosts in the sandbox’s network settings.
Configure SSH destinations separately to use an isolated Git key.
[Network settings](web-access.md#network-access) · [SSH and Git](ssh.md)

### Included command-line tools

Pi, Codex, Claude Code and Antigravity workspaces include the same command-line tools,
including Bash, Git, SSH, Python and Node.js. Read command manuals offline with
`man ls` or `man git`, or use `apropos` to find a command by topic.

| Task | Commands |
| --- | --- |
| Find files and search text | `fd`, `find`, `rg` (ripgrep), `grep`, `tree` |
| Inspect and edit files | `file`, `less`, `nano`, `vi`, `vim`, `sed`, `awk`, `jq`, `column`, `hexdump`, `xxd` |
| Build and patch code | `make`, `gcc`, `g++`, `diff`, `patch`, `pkg-config` |
| Copy and archive files | `rsync`, `tar`, `gzip`, `zip`, `unzip`, `bzip2`, `xz`, `zstd`, `cpio` |
| Inspect processes and open files | `ps`, `top`, `pstree`, `lsof`, `fuser`, `/usr/bin/time` |
| Check network connections | `curl`, `wget`, `ping`, `ip`, `ss`, `netstat`, `getent`, `dig`, `nslookup`, `nc`, `traceroute` |

## See and interact with the agent’s browser

Betterwright is enabled by default for new Pi, Codex, Claude Code and Antigravity
sandboxes. To turn it off, clear **Agent browser · Betterwright** under **Pi features**
for Pi, or **Enable the browser** under **Browser** for the other agents. Add
`--no-browser` when creating a sandbox from the CLI. Updates preserve explicit
saved choices.
Ask the agent to show its browser. Open the link shared in chat to access the live browser
window, including the tab bar and popup windows. Type, click, navigate and switch tabs
normally. Pausing the conversation leaves your tabs open. When you have
finished, tell the agent to continue in the same browser session.

Use **Observe** to stop sending mouse and keyboard input, **Paste text** or
**Copy text** for explicit clipboard transfers, and **Reconnect** after a dropped
connection. Small windows scale the desktop; larger windows resize it.
Manual sign-ins are not saved automatically.

The viewer starts automatically and stops with the container. It listens only on
host loopback and requires a session-specific link. Keep that link private: it
allows browser control and appears in the conversation. Website traffic still
passes through the sandbox’s configured network policy.

If a link stops loading, reopen the sandbox in the browser, then ask
for a fresh link. This repairs the viewer without restarting the browser. Stopping
the sandbox ends its running browser sessions.

### Browser credential protection

Open **Explain…** beside **Protect saved browser vault files** under **Pi features**
for an explanation of saved accounts, shell access and the protection’s limits.

**Protect saved browser vault files** blocks Pi’s file tools from reading
`~/.betterwright/vault` by default. Browser account selection and login still work.
An authorized service login can be passed directly to a local script without
exposing the saved vault.

The inner Bash sandbox hides the private home, and reviewed commands follow
the credential policy. Disabling vault protection removes the extra file-tool
guard. With the inner sandbox and approval reviews both off, Bash can read the
vault even with the checkbox enabled. Editor and Pi extensions running as the
same user can access container files and active browser sessions.
[VS Code extension permissions](https://code.visualstudio.com/docs/configure/extensions/extension-runtime-security)

## Conversation recall

New sandboxes include [pi-compaction-recall](https://github.com/shttty/compaction-recall)
in **Lite** mode. Pi can search conversation history removed by compaction with
`history_grep` and retrieve a passage with `history_expand`.
Lite adds no automatic history hints.

Choose **Conversation recall** under **Pi features** during creation
or under **Settings → Pi features** for an existing sandbox. **Full**
adds automatic hints and may reduce prefix-cache reuse. **Off** disables recall.
The selection applies to both Pi CLI and FrostPi.
For CLI creation, use `"compaction_recall": "lite"`, `"full"` or `"off"` in the
JSON passed to `--options-file`.

## Sandbox activity

The dashboard shows when you created the sandbox, last saved its Factory
settings, and last started its containers. Editing a project file leaves
**Last edited** as it was. Opening a sandbox that’s already running leaves
**Last started** as it was. Dates use your local timezone.

Use **Sort by** or select a date column to sort the list. Choose **Newest first**
or **Oldest first** to change the order. A dash means Factory has no date for
that event, and rows missing the selected date stay at the bottom.

## Testing a local web application

To preview a local web app, ask Pi to start its development server and open
`http://localhost:PORT` in the agent browser. Pi starts the server with
`bash_escalate` because the browser can’t reach servers started with ordinary
`bash`. The server runs inside the main agent sandbox. You can also start
it yourself from the editor terminal.

With `bash_escalate`, run the server in the background and write its output to
a log so Pi can continue. For an npm app, use
`nohup npm run dev >/tmp/dev.log 2>&1 </dev/null &`.

Local browser pages, API requests, WebSockets and popup tabs work without network
approval. External websites still use your network rules. Container `/tmp` is
writable scratch space shared between commands; `$TMPDIR` is private to one
command and removed when it ends.

## Voice input in FrostPi

In **Settings → Model Providers**, expand **Voice input** and choose a local speech server, a connected OpenRouter or Hugging Face provider, or a manual API endpoint. **Find speech models** lists transcription models separately from chat models; you can also enter the ID manually. Local services such as Gufo require rootless Podman and work in both network modes. Hosted speech services use their existing credential companion. See [Voice input](voice-input.md) for setup and CLI discovery.

Factory configures FrostPi’s standard transcription settings to use the existing inference gateway. Only the selected server gets a transcription route; provider credentials stay in the inference companion. A speech-only port is kept out of the chat-model catalogue. Audio uploads stream through the gateway with backpressure; Factory does not impose an additional byte limit on this route. The speech service may enforce its own limits, which are returned in the error diagnostic.

In FrostPi, click the microphone beside the prompt, allow microphone access, speak, then click the checkmark (**Stop recording and transcribe**). The waveform and elapsed time show recording activity against the configured limit. FrostPi finishes and transcribes the recording automatically after 10 minutes by default; change `frostpi.voiceInput.maxRecordingSeconds` in its settings to use another duration. Review and edit the resulting draft before sending it. If you edit or switch chats during transcription, choose **Insert transcript into this chat** to insert the saved result. **Cancel voice input** stops recording or cancels transcription. If the service fails, **Retry transcription** reuses the recording kept in the open view, and the information button reopens the diagnostic. **Discard recording** releases it. Audio is not saved in the chat or draft; closing the view loses any recording kept for retry.
