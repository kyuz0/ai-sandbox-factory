# AI Sandbox Factory

Run Pi, Hermes, OpenCode, Codex, Claude Code or Antigravity in a sandbox with your project folder, saved chats and restricted networking by default. Choose the coding agent when you create the sandbox.

The recommended way to use Pi is **VS Code in your browser with the [FrostPi](https://github.com/kyuz0/pi-vscode-ui) extension**. This is the most feature-rich Pi experience, with chat, files and terminals together. Choose **Browser editor** in Factory. For Codex, Claude Code and Antigravity, this option opens VS Code in your browser with the selected agent’s extension.

[OpenCode](docs/usage.md#opencode) opens its own web interface with the Factory settings and request toolbar. [Hermes](docs/usage.md#hermes) opens in the Hermes Webapp by default on supported Podman hosts. You can also use the selected agent’s CLI. FrostPi and Pi CLI use the same Pi executable and saved chats.

![AI Sandbox Factory dashboard](docs/sandboxes.png)

## Install

Choose your platform. Factory uses **Python 3.11+**, Git, pipx and rootless Podman.

- **[Mac setup](docs/platforms.md#macos)** — Apple Silicon, macOS 15 or later. Install Homebrew and start Podman Machine in Terminal.
- **[Windows setup](docs/platforms.md#windows)** — Windows 11 with WSL2. Install and run Factory inside Ubuntu 26.04.
- **[Linux setup](docs/platforms.md#linux)** — Install the tools with your package manager. Pi CLI also supports Docker on Linux.

With the tools installed, run these commands in your terminal (Ubuntu on Windows).

```sh
pipx ensurepath
pipx install git+https://github.com/kyuz0/ai-sandbox-factory.git
```

Open a new terminal and run `ai-sandbox-factory`. If a required tool is missing
or incompatible, follow the setup message and choose **Refresh**. For a check
without opening the manager, run `ai-sandbox-factory doctor`.

<details>
<summary>Upgrading from Pi Sandbox Factory or Python 3.10?</summary>

If your current Factory installation uses Python 3.10, install Python 3.11 or newer
and use its executable to reinstall Factory, for example
`pipx reinstall --python python3.11 ai-sandbox-factory`.

Previously installed Pi Sandbox Factory? Use **Upgrade now** or
`pipx upgrade pi-sandbox-factory`, then run `pi-sandbox-factory`. Its migration
launcher asks before installing AI Sandbox Factory and moving your saved setup
to the new folders. Project files and saved chats are kept. The old command
continues to forward to the new application. [Migration details](docs/usage.md#upgrade-from-pi-sandbox-factory)

</details>

## Web manager

```sh
ai-sandbox-factory --web-ui
```

Choose **New sandbox** to set up a project or **Open** to launch its saved client.
Use **Settings** to change access, **Requests** to review what an agent needs
and **Jobs** to check progress. The web and terminal managers share your sandboxes.

![Web manager with running and stopped sandboxes and their Open, Start, Stop and Settings controls](docs/web-manager.png)

Choose **Browser editor** as your client
to edit files, chat and use the terminal in VS Code. [Web manager guide](docs/web-manager.md)

## Create a sandbox

Choose **New sandbox** in the web or terminal manager. **Simple** starts with a
fresh setup. Choose **Expert** at the start to use your workstation defaults,
a custom container profile or multiple model connections.

1. **Workspace** — Pick an agent and name the sandbox. Factory suggests
   `~/Sandboxes/<name>`. You can also choose an existing project. Changes the
   agent makes there affect your original files.
2. **Model** — For Pi, Hermes or OpenCode, enter your [local server](docs/usage.md#local-models)
   port and choose **Find models**, or connect a [hosted provider](docs/hosted-models.md)
   or installed plugin. Codex, Claude Code and Antigravity show [Sign-in](docs/usage.md#choose-a-coding-agent) instead.
3. **Access** — Choose **News & reference**, **Developer sites**, both or
   neither. Only News & reference starts checked. Search is a separate choice
   for supported agents. **[Scratch VM](docs/scratch-vm.md)** is off by default.
   On native Linux, enable it for a private Docker guest with root access.
   Run `ai-sandbox-factory scratch doctor` to check the host before first use.
4. **Review** — Check the workspace, model, access and approvals. Choose
   **Create and start sandbox**. If the sandbox still needs a chat model,
   select **Choose a model** in the sandbox list. Save your choice, then
   select **Open**.

For another project, **Use saved setup…** can suggest settings from an eligible
sandbox. [What gets reused](docs/usage.md#simple-setup)

Use **Expert** or **Settings** for [connectors](docs/connectors.md),
[voice](docs/voice-input.md), [Hermes Mobile](docs/usage.md#hermes-mobile-on-a-private-tailnet),
extra folders and other advanced options.

Your agent’s tools and project files are in the **Main agent sandbox**.
Profiles can also add profile services, each in its own container.
**Developer + PostgreSQL** adds a private database that the coding agent can
administer over SSH. Its data is kept until you delete the sandbox. The agent
can read its applied profile recipes separately from project files. See
[profiles](docs/profiles.md#application-containers).

**Resources & environment → Image setup** chooses between tested prebuilt
Factory images and local builds. Custom profile additions are built locally.
[Image setup](docs/image-builds.md)

For Blender rendering or GPU compute, opt in under **Resources & environment →
GPU access**. Select only the GPUs that sandbox needs. [GPU setup and application requirements](docs/gpu.md)

Factory scans prebuilt images for vulnerabilities and checks dependency updates
daily. Cached OS packages are refreshed each Monday. Updates are tested before review.
Verified images are reused when their build inputs are unchanged.
[Image maintenance and scan policy](docs/image-maintenance.md)

The dashboard’s **Updates** column flags built-in sandboxes that can use newer
containers from your installed Factory version. Open **Container updates…** to
review and apply them. Custom profiles are maintained by their owner.
[Checking container updates](docs/image-builds.md#container-updates)

![Built-in SSH and Git and AWS connectors in sandbox settings](docs/connectors.png)

Connect GitHub or GitLab repositories with a token, or use SSH keys. [Repository access](docs/repository-access.md) covers setup, permissions and branch protection. AWS is also built in. [Connectors](docs/connectors.md) explains how to configure them and install an HTTPS connector for another service.

If a hosted-only setup hits a `pasta` error on Linux or WSL, turn off
**Connect to models on this computer**. [Linux local model requirements](docs/platforms.md#linux-local-models)

## Share a sandbox setup

Choose **Actions… → Export settings…** to save the sandbox’s settings and installed
software definitions in one file. On another computer, choose **Import settings…**,
pick a workspace and review the setup. In the browser editor, open **Settings → Export settings**.
[What is included and CLI commands](docs/sharing.md)

## What the sandbox can access

- **[Scratch VM](docs/scratch-vm.md)** — On Linux, give the agent root in a disposable VM with Docker and Compose. Review each request or delegate selected actions under **Resources & environment**.
- **Files:** `/workspace` is your project folder. Edits change the host files.
  Extra folders are read-only until you give them write access. [Folder setup](docs/usage.md#workspace-and-additional-folders)
- **Network:** In **Restricted** mode, the sandbox has no direct external network
  connection. Profile services can communicate on their private network. HTTP
  and HTTPS go through a gateway that checks the destination
  hostname or IP address and port. Approved shell commands still follow those network rules.
  **Unrestricted** gives the container ordinary network access. [Isolation and approvals](docs/architecture.md#restricted-networking)
- **Allowed destinations:** Open **Settings → Network and Web Search → Network**. Then
  select **Website categories** such as **Python**, **npm**, or **GitHub**, or
  add an exact host and port such as `docs.python.org:443`. If a package
  downloads a binary from another host, allow that host too. Editing rules keeps
  the sandbox running, though active connections may drop. [Network settings](docs/web-access.md#network-access)
- **Web search:** Search is off by default. Set up a [search provider for Pi](docs/web-access.md#web-search)
  or turn on [built-in search for Codex, Claude Code or Antigravity](docs/web-access.md#native-coding-agents).
  To open a result in **Restricted** mode, allow the site separately.
- **Connectors:** Give a sandbox access to SSH hosts, Git repositories, AWS or a service your team connects. Set this up under **Review sandbox → Connectors** or **Settings → Connectors**. [Choose or build a connector](docs/connectors.md)

## Use and update sandboxes

Click **Open** beside a sandbox’s name to start working. To use a different
client, choose **Actions… → Open with…** and pick one, such as Pi CLI. [Using a sandbox](docs/usage.md)

Open **Activity** to filter sandbox starts, stops, rebuilds, container updates,
gateway connections and permission requests. The history stays with the sandbox
through rebuilds. [Activity and saved copies](docs/cli.md#activity)

Add Debian packages to a running sandbox with **Actions… → Install system packages…**.
[Installing system packages](docs/usage.md#install-system-packages)

In the browser editor, the small tab at the top opens **Settings** and **Full screen**.
Change network rules, approvals, Web Search and Skills, or install packages,
without returning to the terminal. Review the effect before applying.
[Browser toolbar](docs/browser-editor.md#sandbox-toolbar)

[Use SearXNG](docs/web-access.md#use-searxng) for keyless search in Pi,
FrostPi, Hermes or OpenCode. Pi and Hermes also let you choose backup providers.

Agents can request additional destinations, a Web Search change or installation of
Debian packages for you to review. [Sandbox settings requests](docs/settings-requests.md)

Customize the container profile with **Settings → Container profile → Create editable copy…**.
Factory creates a separate writable copy outside the project for you or your agent.
Use **View editable copy… → Review profile changes…** to review and apply later edits.
Factory keeps existing application data when applying these changes.
[Edit and validate profiles](ai_sandbox_factory/containers/dev/profile-authoring/README.md#edit-the-profile-of-an-existing-sandbox)

Save a sandbox’s chats to a ZIP with **Actions… → Chat history… → Export chat history…**.
[Back up and restore chats](docs/usage.md#back-up-and-restore-chats)

Use **Continue in another sandbox…** to copy a conversation to another coding
agent. [Copy a chat between agents](docs/usage.md#continue-a-chat-with-another-agent)

![FrostPi beside the updated Python route planner, with edits and a passing test run visible](docs/frostpi.png)

*FrostPi updates a hiking route planner and runs its tests in the sandbox.*

Choose **Release notes** beside the new version, press **F1** on the terminal
dashboard, or run `ai-sandbox-factory self-update --notes`. Read the
[upgrade guide](docs/usage.md#update-factory-and-sandboxes) before upgrading.
Upgrade Factory with **Upgrade now** or `pipx upgrade ai-sandbox-factory`.
For Pi, use **Actions… → Update sources and recreate…** to rebuild using the
installed profile (or its saved profile if no longer installed) and current
Factory software. Codex, Claude Code and Antigravity use **Actions… → Rebuild sandbox…**. Factory builds the new image
first, then replaces the main agent sandbox. Project files, saved chats and
application data are kept. Running profile services keep running; a stopped
sandbox stays stopped after rebuilding. **Alerts** offers **Update to FrostPi…**
for older sandboxes. [Sandbox updates](docs/usage.md#update-factory-and-sandboxes)

To manage sandboxes from scripts or another terminal, see the [command-line guide](docs/cli.md).

## Profiles and providers

- A **Profile** can add tools, skills, and instructions for compatible coding
  agents. It can also provide a Dockerfile that adds software and dependencies to Factory’s base
  image. [Profiles](docs/profiles.md)
- A **Provider** connects Pi to a model service. [Providers](docs/providers.md)

Use **Library…** to install a profile or provider from a Git repository or a
local folder. Packages can run code, so install only from sources you trust.

Save reusable extra instructions in **Library → System prompt add-ons** and assign
a copy in **Settings → Custom system prompt add-on**. Pi reads the add-on at the
start of each new turn, including in open chats. [System prompt add-ons](docs/usage.md#system-prompts)

### Optional research profiles

- **Local Knowledge** searches a folder of documents and cites the files it uses. [Setup guide](docs/local-knowledge.md) · [Enable semantic search](docs/local-knowledge.md#turn-embeddings-on) · [Return to keyword search](docs/local-knowledge.md#turn-embeddings-off)
- **Deep Web Research** searches the web and writes a report with sources. [Setup guide](docs/deep-web-research.md)

For a walkthrough, choose **Getting started…** beside either profile or type
`/profile-guide` in Pi or FrostPi.

## Further reading

- [Browser editor](docs/browser-editor.md) · [Agent browser and vault protection](docs/usage.md#see-and-interact-with-the-agents-browser) · [Slack](docs/communications.md)
- [Approval modes](docs/approvals.md) · [SSH](docs/ssh.md) · [Git repository permissions](docs/repository-access.md) · [AWS access](docs/aws-access.md) · [Advisors](docs/advisors.md)
- [Development and tests](TESTING.md) · [Agent guide](AGENTS.md)

See [Voice input](docs/voice-input.md) for local discovery, hosted speech services and CLI configuration.
