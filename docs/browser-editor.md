# Browser editor

**Browser editor** runs VS Code in your browser with the extension for your selected
coding agent: FrostPi for Pi, or the Codex, Claude Code or Antigravity extension.
VS Code with FrostPi is the recommended, most feature-rich way to use Pi.
The browser editor is the default with rootless Podman on Linux, Windows
through WSL2, and macOS through Podman Machine. The editor and its extensions run inside the
main agent sandbox. Choose **Actions… → Open with…** to use the selected agent's CLI instead.
The browser editor supports amd64 and arm64 containers. [Platform setup](platforms.md)

FrostPi previews images Pi receives from tools such as `read` and Betterwright.
Click an image to enlarge it. You can see it again when you reopen the saved chat.

In FrostPi, Enter sends your prompt and Shift+Enter inserts a newline. To use
Enter for newlines instead, turn off **FrostPi: Composer: Send On Enter** in
VS Code Settings. Factory preserves your choice when reopening the editor.

FrostPi saves your unsent prompt as you type, separately for each saved chat.
Reopening the chat restores its draft. With an empty composer, press Up to
recover the last prompt you were typing. Temporary chats do not keep drafts
after they close.

## Open a sandbox

Leave **Open the browser editor when ready** checked to open the selected agent's editor when the sandbox
starts. The first launch downloads the pinned version of code-server for the
container’s architecture. Codex, Claude Code and Antigravity also download their pinned VS Code extension.
[Create a sandbox](../README.md#create-a-sandbox)

The selected workspace opens trusted, in dark mode, with the selected agent's chat
on the right. The built-in VS Code chat is hidden. FrostPi's first chat shows the
approval mode; select your model and start a conversation.
Files in `/workspace` are your project files; additional mounts appear under `/mnt`.

To give FrostPi the full editor width, choose **Maximize Secondary Side Bar**
in the chat panel’s top-right corner. The conversation and composer expand with
the panel. Use **Restore Secondary Side Bar** to return to your files.

The Codex, Claude Code and Antigravity extensions use the sandbox’s sign-in.
To copy or sign in to an account later, open **Settings → Sign-in** in Factory.
You can open the editor before signing in. Account credentials stay in a separate
container. [Sign-in options](usage.md#choose-a-coding-agent)

Codex opens directly to chat without its welcome walkthrough. Its native model,
reasoning and approval controls remain available.

## Sandbox toolbar

Select the small tab at the top centre of the page to open **Settings** or
**Full screen**. The toolbar hides while you work in the editor. Escape closes
the settings panel without applying its draft. Drafts remain while this page is open;
**Discard section** resets the current section.

Settings shows the choices relevant to this sandbox:

| Setting | Available changes |
| --- | --- |
| Network mode | Restricted or Unrestricted |
| Allowed destinations | Hosts, ports and website categories in Restricted mode |
| Approvals / Approvals & sandbox | The selected agent's approval mode; Pi's file and command protections |
| Pi features | Optional subagents, conversation recall, Betterwright, question forms, goals and scheduled prompts |
| Web Search | Pi search providers, search mode and private API keys; built-in search for Codex, Claude Code and Antigravity |
| Skills | Select saved or library skills; discover and add skills from a Git source or local folder |
| Browser | The agent browser for Codex, Claude Code and Antigravity |
| Resources | Memory limit and prebuilt or locally built images |
| Starting directory | The folder used by the next client or terminal launch |
| Install system packages | Debian packages installed in the running container |
| Container profile | Create an editable copy, review file changes and apply them |
| Connectors | SSH destinations and Git author, AWS access, and requests granted to installed connectors |

Website categories keep the TUI's groups: **Developer services**, **Hermes**, **Authentication**
and **Topics**. Expand a group to choose individual categories, or use its checkbox
to select or clear the entire group. Search keeps matching categories under their
group headings; group checkboxes still affect the whole group.

Edit any number of sections, then select **Review changes**. Switching sections
keeps your edits; each changed area is marked **Changed**. The grouped review
shows the current and proposed values for every edited section. Choose **Apply
changes** once to apply the entire review. Going back keeps the draft, and
**Discard section** clears only the section you are viewing.

The review explains whether applying will interrupt work or take effect on a later launch.
The editor reconnects at its original address after a successful replacement.
Package installation and live destination changes leave it running.
Failures keep their diagnostic output in the panel so you can correct the input
and retry. Closing the panel or reloading the page does not cancel an accepted job.
When a later step fails, the result lists completed and remaining steps. Review
the remaining changes before retrying. Edits made while an update runs remain in
your next draft. Factory’s terminal Settings screen uses the same grouped review
and keeps its draft when you close and reopen it during that Factory session.

Under **Container profile**, choose **Create editable copy** to create a
separate copy outside your project. Your agent can edit it at
`/opt/sandbox/profile`. Then choose **Review profile changes** to inspect the
files and affected services before applying. [Editable profiles](profiles.md#write-a-profile)

![Creating an editable container profile in the browser toolbar](container-profile-browser.png)

**Connectors** lists the services installed on the computer running Factory,
including connectors you add. Choose a service, select its access, then review
and apply. SSH destinations can be entered individually or imported from your
host SSH aliases. AWS can use a saved access profile or settings for this sandbox.
Private-key setup and service sign-in stay on the host; **More information**
shows the setup instructions. [Connector setup](connectors.md)

Model connections, sign-ins and additional host folders keep
their existing Factory forms. Open **More information** in a section for details
about its settings.

For Pi, open **Web Search → Add provider** to add Exa, OpenAI, Brave Search,
Tavily or SearXNG. Enter a key in the provider's form; an empty field keeps its
saved key for the same endpoint. **Remove saved API key** removes it explicitly.
For a keyed provider, a new endpoint needs its own key. **Search mode** selects
Automatic fallback or Only one configured provider. Review shows whether applying
will restart the main agent sandbox. Changing only a key keeps it running.

Under **Skills**, select saved sandbox copies or versions from the skill library.
Choose **Add skills from source**, enter a Git URL or a folder on the computer
running Factory, then **Find skills**. Select the skills and review before applying.
Factory validates the reviewed files, saves library copies and adds them to this
sandbox. When choosing a library version, deselect the saved copy with the same
name. Importing from source can update an installed skill; review names the
versions it replaces. Deselecting removes a skill from this sandbox; its library copy remains.

Factory runs the toolbar on the host, at a separate address from the editor.
After upgrading Factory, choose **Open** to load the updated toolbar. Factory
refreshes its controls without stopping the browser editor or changing its address.
The one-use link that **Open** opens, or the CLI prints with `--no-open`, connects
this browser tab to this sandbox's controls. Treat that link as private. Reloading the connected tab works; to
connect a new tab or recover after Factory's toolbar process restarts, choose
**Open** again. Editor extensions and agents do not receive control credentials.

Open **Settings → Export settings** to download this sandbox’s saved settings and applied container profile
definitions. Edits still in the form are not included. Use **Import settings…** in
the TUI or `create --from-settings` on the destination computer to create a sandbox.
[Sharing a setup](sharing.md)

## Chat attachments

Paste an image into Codex, or use the attachment button in Claude Code or
Antigravity. Antigravity also accepts file attachments. The agent sends
attachments to your selected model with the message. **Allow file uploads**
controls Explorer uploads and can stay off when attaching something to a chat.

![Antigravity interpreting an image attached to a chat message](antigravity-attachments.png)

## Approvals and web search

Under **Settings → Approvals**, choose how the selected agent handles tool requests.
Codex defaults to **Approve for me**, Claude to **Auto**, and Antigravity to
**Allow configured tools**. Choose **Ask for approval** to review requests that
need permission. These settings apply to the CLI and browser editor the next
time you start the sandbox. Saving leaves running work alone.
Codex and Claude also offer native chat controls for changing an individual session’s mode.

![Choosing automatic or manual tool approvals during sandbox setup](native-approvals.png)

The built-in search tool starts off for all three agents. Turn it on under
**Settings → Web Search** in the browser toolbar, or **Settings → Network and
Web Search** in the TUI. [Web search settings](web-access.md#native-coding-agents)

## Close, stop or reconnect

In Codex, **Stop** ends the current reply. A command it started may keep running.
Ask Codex to stop that command if you also want to end it.

Closing the tab or manager leaves the editor running. Choose **Open** beside the
sandbox to return to it. **Actions… → Stop browser editor** stops the editor and its terminals,
active FrostPi runs and scheduled prompts. Pi CLI sessions remain independent.
Stopping the sandbox stops both clients.

When an update or rebuild replaces the main agent sandbox, Factory restarts an
open editor at the same address with its existing connection settings. Refresh
that browser tab to reconnect; changes applied from the toolbar reconnect it
automatically. If replacement fails, the previous sandbox and
editor are restored. An editor that was closed stays closed.

## Upload files in VS Code

Under **Editor**, select **Browser editor** and check **Allow file uploads**. For an existing sandbox, open **Settings → Editor**, save the change and reopen the editor. Uploads are off by default.

Drag files from your computer onto a writable folder in Explorer, or right-click the folder and choose **Upload…**. Files placed in `/workspace` also appear in the project folder on your host.

![Browser editor and Antigravity CLI choices in Settings](agent-editor.png)

## Connection settings

During creation, expand **Editor → Browser connection**. For a saved sandbox,
use **Settings → Editor → Browser connection**.

- **Listen address:** empty chooses a separate local-only address for each sandbox.
  Enter a specific IP address and enable a password to use a custom address.
- **Port:** empty chooses an available port and remembers it. Enter a port to fix it.
- **Require a password:** off by default. Enter a password or choose **Generate**;
  **Show password** lets you copy it. Only its hash is saved.

Changing settings stops a running editor. Use **Open** to launch it again.
Creating from another sandbox copies the editor choice and upload setting. Connection addresses and
passwords start fresh.

To connect from another computer, enter the host's interface IP, enable a password
and supply an HTTPS certificate and private key. These fields appear when the
address is non-local. The certificate must be trusted by the connecting browser
and cover that IP. FrostPi's webviews require a secure browser context. The key
stays on the host. Factory needs read access to the certificate and the
unencrypted private key.

## Choose a client

**Settings → Editor** changes the default client. **Actions… → Open with…** selects a client
for one launch. Pi CLI and the browser editor share workspace files and Pi chats.

After upgrading, Pi sandboxes that had the former desktop client selected open in Pi CLI.
Choose **Browser editor** in **Settings → Editor** to change the default.

## Command line

```sh
ai-sandbox-factory open NAME
ai-sandbox-factory open NAME --editor pi
ai-sandbox-factory browser-editor NAME --background
ai-sandbox-factory browser-editor NAME --stop
```

`open` uses the saved client. The `browser-editor` command without `--background`
runs a newly opened editor in the foreground; Ctrl+C stops it. Opening an editor
that is already running leaves its existing supervisor in charge. `--no-open`
prints the editor address and one-use toolbar link without opening a tab.

## Access boundaries

The editor backend, FrostPi and its tools can access the selected workspace,
additional mounts and container home. Container mounts enforce read-only folders.
Do not mount a directory containing secrets that extensions should not read.

Browser extensions run in the browser's web worker environment. They have no
unrestricted host filesystem or local terminal. Explicit browser file grants,
clipboard permissions and uploads can expose data; use a separate browser profile
and grant only what you intend to share. The launcher checks Host and Origin on
HTTP and WebSocket requests. Local access is passwordless by default; enable a password on a shared computer. With a password
enabled, code-server authenticates both HTTP and WebSocket sessions.

The container network policy controls backend traffic, including extension package
downloads. Gallery searches and other browser-side requests can use the host
browser’s network. Seeing an extension in search does not mean its package can
be downloaded inside the sandbox.

[FrostPi checks](../TESTING.md#frostpi-editor-and-shared-pi-goals) cover first
launch, reviewer prompts and handoff to Pi CLI. [Browser editor checks](../TESTING.md#browser-editor)
cover login protection, untrusted extensions and session cleanup.

## References

- [VS Code execution location and client resources](https://code.visualstudio.com/api/advanced-topics/remote-extensions#execution-location-and-access-to-client-resources)
- [code-server architecture and differences](https://coder.com/docs/code-server/FAQ)
- [Browser filesystem access](https://developer.mozilla.org/en-US/docs/Web/API/File_System_API)

## File updates

Explorer normally updates through native filesystem notifications. If an editor
file or folder watcher cannot start because a Linux watch limit is exhausted,
Factory polls that path every two seconds instead. This does not change host
kernel settings. Recursive watchers used by other extensions can still require
available native watches. Stopping unused sandboxes frees their watcher resources.
