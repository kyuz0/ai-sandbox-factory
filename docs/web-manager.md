# Local web manager

Run `ai-sandbox-factory --web-ui` in Terminal on macOS, Ubuntu on Windows, or
your Linux shell. It opens the same sandboxes you see in the terminal manager.
Opening the manager leaves running and stopped sandboxes as they are.

![Sandbox list with the New sandbox button and per-project actions](web-manager.png)

- **New sandbox** creates a workspace. Choose **Browser editor** to work in VS Code.
- **Open** launches the saved client. Allow popups for browser editors. For a terminal client, use the command shown.
- **Settings** saves drafts while you edit. Review the changes before applying them.
- **Requests** lets you review access an agent has requested. **Jobs** shows progress, results and failures, even after you close the tab.

The web manager listens only on your computer. [Pairing and shutdown](#open-and-stop)

For an existing Codex, Claude Code or Antigravity sandbox, choose
**Settings → Sign-in**. **Sign in** gives you a command to run in your terminal.
Where available, **Copy sign-in from this computer** lets you review and replace
the sandbox account without entering credentials in the browser.

To add skills to Pi, open **Settings → Skills → Add skills from source**.
Enter a repository URL or local folder, choose **Find skills**, then select the
skills and choose **Review all changes**.

## Live activity

Open **Activity** to see connections recorded by gateways and companion services.
Direct traffic from unrestricted sandboxes bypasses the gateway and does not appear here.
Use **Pause** to hold the table still while you inspect a connection.

Select a destination to expand it. Use the arrows beside the page number to
move through its events 25 at a time.
Choose **Grouped** to switch to a flat list of individual events. Select **View**
for details, then press Escape or select Close to return to the table.

## Troubleshooting

Choose a sandbox’s **More actions → Troubleshooting**. **Containers** shows each
container’s purpose and state. **Logs** reads the selected container when you
choose **Read logs**; change **Recent log lines** to request a different amount.
Switching away from Logs cancels a pending read and keeps sandbox processes running.
**Refresh details** updates the available containers and alerts.

The browser keeps the newest 64 KiB of log output and omits a cut leading line.
It labels omitted output and reports an unsuccessful engine exit with its diagnostic.
For complete output or continuous updates, use the native command:

```sh
ai-sandbox-factory logs SANDBOX --container CONTAINER --follow
```

**Profile** shows the applied profile’s recorded information and optional guide.
**Alerts** shows native Factory notices and links an active settings request to
its review.

**Maintenance** offers **Container updates**, **Rebuild**, and **Stop editor**.
Review the affected containers before applying an update or rebuild. These
actions keep workspace files and the sandbox’s private home. Stopping the editor
keeps the main agent sandbox running. **Open with browser editor** uses the
browser for this launch and keeps the saved client choice. Terminal actions show
the native command for opening the CLI client or a shell. Pi’s **MCP connections**
section checks configured connections when expanded and requested.

## Open and stop

From an installed checkout or package:

```sh
ai-sandbox-factory --web-ui
```

Factory opens your browser and prints a separate backup link in the terminal.
Each link works once and expires after two minutes. If you need a fresh link
without opening another tab, run `ai-sandbox-factory web --no-browser`.
Use `ai-sandbox-factory web --port 8765` to choose a port. Running
`web` again creates a fresh link for the same controller. Keep pairing links
private. The browser removes the code from its address after pairing.

```sh
ai-sandbox-factory web status
ai-sandbox-factory web stop
```

After a Factory update, run `ai-sandbox-factory --web-ui`. If another version is
still running, type **y** to restart the web manager or press Enter to leave it
running. A restart disconnects existing manager tabs. Sandboxes keep running
and saved drafts are preserved. In a script, use the command printed by Factory
to stop and reopen the manager.

When a newer Factory release is available, a notice shows the installed and
available versions and `pipx upgrade ai-sandbox-factory`. Run the update in your
terminal, then run `ai-sandbox-factory --web-ui` again. Installations managed another
way should use their original installation method.

Library uses tabs for Profiles, Provider plugins, Skills, AWS access, System
prompt add-ons and Updates. Package and skill lists support search by name, description or
source and show 25 items per page. Choose an item's name to read its complete
description, source, folder and revision in a details dialog. Updating Library
keeps already applied sandbox snapshots.

A separate state root is useful for local UI experiments:

```sh
ai-sandbox-factory --state-dir /tmp/factory-web-demo/state web --no-browser
```

That root needs saved sandbox configurations to populate its inventory. The web
manager does not create example sandboxes or seed fictitious running containers.

## Create and copy

Choose **New sandbox** for [Simple setup](usage.md#simple-setup).
The four steps are **Workspace → Model → Access → Review**. Agents with their
own accounts show **Sign-in** in place of Model. Use **Change** on Review to
edit a choice and return. **All settings** shows the full configuration.

For workstation defaults, additional folders, multiple providers or custom
rules, choose **Expert** before editing.

1. Give the sandbox a name, pick a coding agent and enter or
   browse for your workspace folder. If the folder is new, turn on **Create the
   workspace folder if it does not exist** below the path.
2. Choose **Continue to settings**. Keep your defaults or change the editor,
   folders, network and resources. **Back** keeps your edits.
3. Choose **Review sandbox**. Use **Edit** to change a section. When ready,
   choose **Create and start sandbox**. Follow progress in **Jobs** and choose
   **Open** when the sandbox is ready.

Allowed destinations apply only to **Restricted** networking. **Unrestricted**
ignores them. Switch back to **Restricted** while editing to see your entries.

In step 2, open **Model Providers** to connect Pi to a local server, a hosted
provider or both.

- **Local server** — Start your server and enter its port in **Local model ports**.
  Separate multiple ports with commas, for example `8000,8081`. Leave **No API key**
  selected unless the server requires one. Both network modes support local servers.
  Factory looks for models when it creates the sandbox.
- **Hosted provider** — Choose **Add hosted provider…**, find your provider and
  add it. Enter its connection details in the form that opens.

Once the sandbox is ready, choose **More actions → Models** to set your default
model. To let Pi consult another agent, turn it on under **Advisors**.
You can copy its sign-in from this computer using the switch beneath that
advisor, or sign in after setup.

In a filtered group, **Select shown** and **Clear shown** affect only visible
matches. Clear the search to select or clear the whole group.

Resources also accepts an optional environment file and, for Pi, a settings
folder used to seed its private home.
If defaults change while the form is open, **Copy edits into current defaults**
creates a separate draft for a fresh review and keeps the original. Older New
drafts without a recorded baseline use the same explicit step.
Named sections show their current choices and expand to edit. Collapsing a
section keeps its draft.
The Pi folder needs a valid `models.json` for restricted networking. These host paths
are left empty when copying a sandbox; file-upload permission is retained.
Choose a Library prompt add-on,
write custom instructions, or keep the agent’s usual prompt. Under **Model Providers**,
choose **Add hosted provider…** or **Add provider plugin…**.
Selected providers stay in the list. Choose **Edit**
to change their settings. Enter credentials or choose a saved key for the endpoint.
Under **Connectors**, choose **Configure** for the service you want to use,
then select its permitted operations. **Configure SSH & Git** also contains SSH
key setup and repository token inputs. Saving a
service token on this computer is a separate choice shown in the review.
Private fields such as provider keys and the browser editor password stay in the
current form. When you resume a draft, reenter the credentials its selections need.

Edits save as you type. Use **Saved creation drafts** to resume a draft
or **Back to editing** to return from review. **Discard draft…** asks before removing that exact draft. Creation
and settings drafts remain separate.

Before Apply, the browser saves the exact submission receipt. After a lost reply
or reload, **Check creation submission** recovers that job without starting a
second creation. If the browser cannot save the receipt, no submission is sent.

For a new Pi sandbox, selected saved Web Search keys are reused only for matching
providers and endpoints. They travel privately to the creation worker. If a selected
key changes after review, review the retained draft again before creating it.

**More actions → Copy settings** starts from the source’s applied package
snapshots. Choose a new name and workspace. The review includes retained choices;
the source’s private home, saved chats and credentials are not copied. Changed
source settings require a new review. An existing sandbox or conflicting container
resource blocks creation without deleting it. Project folders must be outside
Factory’s private state root.

**Review name conflicts…** checks the saved public creation choices without
consuming entered credentials. If that name has container resources, inspect
the exact containers, private volumes and networks; volume backup commands use
the selected Podman connection. Type the target name and acknowledge every
listed resource kind before deletion. The creation form stays open with its
entered credentials and edits. Cleanup never creates the sandbox automatically;
return to the draft and use **Review sandbox** when ready.

For an interrupted creation that has not reached container preparation,
**More actions → Delete incomplete creation…** reviews only its reserved partial
state. It keeps host project files, drafts and container resources. Changed or
unrecognized state is preserved. Later creation checkpoints use the ordinary
sandbox deletion review instead.

A lost cleanup reply keeps the exact public consent and invocation in this
browser. **Retry exact cleanup** returns the original admitted job or submits
that same request if it never reached Factory. After a reload, use the
**Unconfirmed cleanup submissions** list. Unknown or unreadable receipts remain
available for investigation in Jobs; they do not authorize a fresh deletion.

In the completed job’s **View details**, **Finish sandbox setup** offers the actions
you selected during creation. Choose SSH setup, model selection, sign-in or
**Open client** to continue. Interactive sign-in and SSH import use a command
you run in a host terminal. These actions check the created sandbox instance
and its current settings before proceeding.

Jobs show the creation stage and **Cancel creation**. Cancellation requests are
acknowledged separately from finished cleanup. Accepted cancellation uses the
existing creation worker’s cleanup and keeps the workspace and saved draft.
A request arriving after creation finishes does not undo the completed sandbox.
If a worker stops without confirming its result or cleanup, Jobs retains the
uncertainty and its diagnostic. Inspect that exact partial sandbox before deleting
it or choosing another name; Factory never automatically repeats the creation.

## Workstation defaults

Choose **Defaults** in the navigation to edit reusable choices for new sandboxes.
Sections follow the terminal manager’s order. Review the combined changes before
**Save defaults**. Existing sandboxes keep their saved configurations.

Defaults have separate saved drafts and Jobs. If the workstation settings change
while a form is open, the old draft is kept. **Copy saved edits into a new draft**
uses the current baseline and keeps the original draft available. Entered Web
Search keys stay in the current form; resumed drafts require key reentry. A lost
Apply reply keeps an exact retry receipt so retrying recovers the original job.

## Choose host folders

In New sandbox, **Browse workspace folder…** opens the folders on the computer
running Factory. Enter a path and choose **Go**, or navigate the folder list.
**Show hidden folders** includes dot directories. Large lists have page controls.
**Use this folder** updates the creation draft; **Cancel** or Escape keeps the
previous field. You can also type the workspace path directly in the form.

Under **Settings → Folders**, **Browse starting directory…** selects the workspace
root or one of its subfolders. It saves a relative path in the settings draft and
joins the combined review. A starting-directory-only change applies to the next
client or terminal launch. Links outside the workspace cannot be selected here.
Browsing reads directory metadata only and does not create folders or grant mounts.
If a path cannot be read, the picker keeps it with its diagnostic so you can
correct it or return to Home folder or Workspace root.

In New, Copy or **Settings → Folders**, choose **Add host folder** for an
additional mount. Enter or browse its host path, then give it a name under `/mnt`
or leave the name empty to use the folder name. New grants are read-only; turn
off **Read-only** to allow the agent to change those host files. Each grant has
its own removal button. Removal keeps the host files. Copied grants can be edited
or removed before creation.

Folder edits save with the other draft fields, including incomplete entries.
Review identifies a missing or conflicting folder without discarding the draft.
The review shows the resolved host paths, mount names and access modes. Applying
changed mounts replaces sandbox processes while keeping the workspace and saved
home. A reviewed folder that changes location requires a fresh review.

## Private service setup

**Manage Slack tokens**, **Manage SSH key**, **Manage repository tokens** and
**Manage advisor sign-ins** open private setup from their corresponding Settings
section. Apply permission
changes before setting up access; leaving for setup saves the separate settings
draft. Returning to Settings lists that draft so it can be resumed.

Setup shows the saved credential’s presence when its companion can be checked.
Unavailable status does not mean the credential is absent. Token reviews name
the sandbox and destination, including the repository’s hosting service and
project. Entered tokens stay in the current form and require reentry after
reloading or resuming a public setup draft. A lost submission reply can recover
only that exact accepted job.

SSH key generation displays the public key after completion. **Unlock in
terminal** and **Sign in in terminal** show the native commands for interactive
authentication; **Check status after returning** reads the current companion
state. Advisor credential presence does not verify the remote account.

## Settings drafts

Open a sandbox’s **Settings**, edit any supported areas, then choose **Review all
changes**. Switching areas keeps the draft. The review groups current and proposed
values across every changed area, using the same compiler as terminal settings.

Under **Resources & environment → Container profile**, choose **Create editable
copy**, enter a new or empty host folder, then choose **Review all changes**.
Apply attaches the folder at `/opt/sandbox/profile`. After editing its files,
choose **Review profile changes** and review the changed files, diff and
affected services. You can apply profile edits and other settings together in
one replacement. The review identifies interrupted processes and retained data.
If the source changes before Apply, review it again to include the latest edits.
An unchanged profile has no rebuild to apply. Failed preparation keeps the
editable folder and draft for recovery.

Under **Network and Web Search**, enter a provider’s API key in its password
field. Review shows the credential destination and whether the key will be saved,
replaced or removed. Keys remain only in that tab until Apply; saved drafts,
reviews and Jobs never contain them. Resuming another draft or leaving the form
asks before clearing entered credentials. Reenter replacement keys when resuming
a saved draft. Key-only changes keep the main sandbox running.
**Back to editing** keeps the edits. **Apply all changes** starts one background
settings job and opens Jobs. Closing the browser or stopping the web controller
does not cancel that admitted job. Its result and confirmed steps remain under
the state root’s private `.manager/jobs`, including after the sandbox is deleted.
An interrupted job with unconfirmed effects is marked uncertain; Factory does
not automatically repeat it.

Drafts are saved in private host storage under the selected state root’s
`.manager/drafts`. Reopen Settings and expand **Saved drafts** to resume one.
Saved drafts are bound to the original sandbox instance; recreating a sandbox
with the same name does not give it the old instance’s draft. Explicit discard
asks for confirmation and checks the saved revision. Conflicting or failed saves
keep the in-memory edits, pause autosaving and offer retry or a separate new draft.

Credential fields are excluded from drafts. Use private service setup for tokens
and sign-ins. Interactive authentication and existing SSH private-key import use
the displayed terminal commands.

## Transfer settings and chats

From a sandbox’s **More actions** menu, choose **Transfer settings and chats**.
**Export settings** writes the applied settings and saved software packages to a
new ZIP file. **Export chats** writes saved chat history to a separate ZIP file.
Choose an existing folder on the computer running Factory and a new filename.

To create a sandbox from a settings ZIP, choose **New sandbox → Import settings
from a ZIP**, enter its path on the computer running Factory, then choose
**Inspect settings ZIP**. Factory verifies and retains an independent copy of the
archive. Choose a new sandbox name and workspace, and resolve any local folder
or connection requirements before reviewing creation. The imported packages
remain tied to the verified ZIP even if their Library entries change.

Credentials are excluded from settings archives. Enter the recipient's keys in
the corresponding creation sections. Any offered workstation token save is
shown separately in the review; a saved token remains on the computer if later
sandbox creation fails. Interrupted replies retain the inspected ZIP and saved
draft for recovery. Discarding that draft leaves the selected source ZIP intact.
Retrying an interrupted inspection verifies its retained copy before reopening
the source. If that copy is incomplete, **Inspect source in a new draft** starts
a separate inspection and keeps the interrupted copy.

**Import chats** accepts a Factory chat ZIP or an individual Pi JSONL file for a
Pi sandbox. Pi adds missing conversations and skips existing conversation IDs.
Other coding agents require a stopped sandbox, an empty chat history and a
Factory backup for the same agent and starting folder. Their exports also
require a stopped sandbox. Factory keeps a private copy of the selected import
until it confirms success. The selected host file stays in place.

Review the host path before applying. Open the transfer in **Jobs** for its
path, available counts and archive digest when provided. After an interrupted
reply, **Check transfer submission** retrieves the original job.

## Continue a chat in another sandbox

Choose **More actions → Continue in another sandbox** after stopping both
sandboxes. **Read saved chats** keeps a private snapshot of the source history.
Search the compact chat list, select a conversation and choose the destination.
**Preview copy** shows conversion warnings before **Copy chat** creates a new
conversation through the same converter used by the terminal manager. Existing
chats and project files are kept. The destination can use a different coding agent;
this converter writes Pi, Codex and Claude Code conversations.

Saved snapshots and selections remain available after navigation or a restart.
**Recover snapshot** verifies an interrupted retained copy without rereading the
source. If that copy is incomplete, **Read a new snapshot** starts a separate
inspection and keeps the interrupted attempt. A lost Apply reply retains an exact
submission receipt; **Check chat copy submission** recovers its original job.
An uncertain result is kept in Jobs and is never repeated automatically.

## Connector grants

Under **Settings → Connectors**, **SSH & Git** accepts repository URLs, access
levels, SSH destinations and a sandbox Git author. Repository rows infer GitHub
or GitLab for their public hosts; choose the hosting service for another host.
**Advanced options** keeps branch naming guidance and issue-write access separate
from the main connection choices. Switching access levels keeps your draft choices;
read-only grants exclude issue writes when reviewed and applied.

SSH destinations need an alias, username, exact hostname and port. Factory reads
trusted host keys from the selected `known_hosts` file for new destinations.
Unchanged destinations keep their pinned keys. Apply destinations before opening
**Manage SSH key** to generate or show a key. Importing an existing private key
uses the terminal command. Tokens and private keys stay out of these draft
forms; paste an HTTPS project URL without credentials or query strings.

**AWS** selects an existing access profile or a host AWS profile, IAM role, region
and explicit action/resource rows for this sandbox. These grants join repository,
SSH and other settings in one combined review and Apply. **Manage repository tokens**
opens project-bound token setup; **Manage SSH key** opens key setup. AWS host sign-in
uses its existing terminal command. The browser grant form does not perform
authentication or test live service access.

## Communications

Under **Settings → Communications**, **Enable Slack tools** lets Pi read channels,
search messages, download files and send replies through the configured Slack
account. This permission joins the same global review as other settings.

Enabling access does not copy tokens or verify a Slack sign-in. Configure tokens
separately through **Manage Slack tokens** after Apply. Disabling access removes the
managed Slack extension while retaining the sandbox’s saved credentials and files.

## Pi advisors

Under **Settings → Advisors (Codex/Claude/Antigravity)**, select the advisors Pi
may consult. Optional Claude and Antigravity model preferences have their own
collapsed groups and can be saved before enabling that advisor. **Usage and
network** sets a positive call limit per chat and additional destinations for
all enabled advisors. Clear the call limit to remove it.

The existing default advisor stays first while it remains enabled. Removing it
uses the first remaining advisor; the combined review shows the final order.
Other settings edits keep that order and existing Antigravity effort preferences.
Advisor permissions join the global review and Apply, which restarts sandbox
processes while preserving project files and the private home.

Enabling an advisor does not copy host credentials or verify its account. Apply
first, then open **Manage advisor sign-ins** to copy the selected host sign-in or
get its interactive sign-in command. Sign-in setup remains separate from saved
permission and model preferences. These controls
are available only for Pi in the host web manager and terminal settings.

## Document search

Under **Settings → Document search**, choose Keyword search or Semantic search.
For Semantic search, choose a configured embedding provider and use **Find embedding
models**, or enter the model ID directly. A custom server accepts an API base URL
and model ID. It must be reachable without putting credentials in that URL.

Discovery reads model metadata; it does not send documents or search queries.
Your entered model ID stays available after a failed lookup or a provider change.
Changing the search mode joins the global review and Apply with your other edits.
The existing offline mode can be retained when already configured.

Use **Folders** to add documents, keeping the mount read-only when appropriate.
After choosing Semantic search, ask Pi to index the selected folder. Document
passages and search queries go to the chosen embedding service. Switching back to
Keyword search keeps the index and the source documents. **Explain** describes
these effects before you apply the change.

## Editor and environment

Under **Settings → Editor**, choose the browser editor or the agent’s terminal
client. **Allow file uploads** controls browser uploads. Expand **Browser connection**
for the listen address, port, password and HTTPS files. Leave address and port empty
for an automatic local connection. A custom listen address requires a password;
a non-local interface also requires a certificate and an unencrypted private key.

New passwords stay in the current form and are excluded from saved drafts,
reviews and job records. Navigation asks before clearing one. A recovered draft
that selects **Set a new password** requires the password again. Applying saves
only a salted password hash in the sandbox’s private host preferences. Explicitly
discarding that draft also asks before clearing the new password.

An editor change joins the global review and runs after configuration changes.
If the browser editor is open, Apply closes it and interrupts its active reply.
Project files and saved conversations are kept. Choose **Open** afterward to use
the selected client and connection. An editor-only change does not replace or
start sandbox containers. Jobs distinguishes a confirmed save, a failed save with
restored preferences, and uncertain persistence; it never repeats uncertain work.

Under **Settings → Resources & environment**, select a file of literal
`UPPERCASE_NAME=value` entries or clear its path to disconnect it. The review
shows the selected path without its contents. Applying a changed environment file
uses the normal sandbox replacement, preserving the project and private home.
The file is read again when the container starts. A changed target after review
requires another review; Factory private state cannot be selected as an environment
file. Keep managed provider credentials in **Model connections**.

**Browse file…** opens a metadata-only picker for environment and HTTPS files.
Choose a regular file and select **Use this file**; Cancel keeps the previous field.
These host-only preferences are available in the web manager and terminal manager,
and are excluded from the embedded sandbox toolbar.

## Model catalogues and choices

Under **Settings → Model Providers → Local models**, enter the host-local server
ports or ranges. The change joins edits from other settings areas in one review
and Apply. Factory includes the local provider and required gateway destinations
while keeping other network rules. Leave the ports empty to turn off local chat
discovery. Voice input has its own service setting. Host-local connections require
rootless Podman and work in both network modes.

**Provider plugins** lists installed packages and the versions already applied to
this sandbox. Enable or disable a plugin and edit its public settings alongside
other areas, then review them together. Required destinations are included in the
review. Apply builds one replacement and keeps the workspace, private home and
saved conversations. Installing or updating a Library package does not change an
existing sandbox's applied version.

Keys use the separate credential controls. A saved endpoint containing URL
credentials or a query string is hidden; replace that endpoint or disable its
plugin to change it. Ordinary incomplete edits remain recoverable drafts.
After installation, refresh a managed plugin's catalogue in Models. Custom
adapters can be configured from Models as described below, or with
`ai-sandbox-factory configure SANDBOX --provider PROVIDER`.
Package installation and source updates are available in Library.

## Library packages

**Library → Updates** shows registered profiles, provider plugins and skills.
Choose a package name to see its check times and the sandboxes that use it.
The manager checks sources every eight hours while open. Save a different
interval in whole hours, enter 0 for manual checks only or choose **Check now**
to refresh the results. The web manager, TUI and CLI share this preference.

Factory checks Git refs together for packages from the same repository. It
compares the selected folders when a branch moves. Tags and commit pins stay
fixed. A separate dependency status covers a package's declared Git source.
Older registrations may lack the revision needed for comparison. Fetch the
package again to record it. If Git sign-in fails, restore access on the host
and choose **Check now**.

**Source update available** means the source differs from the Library. Use
**Fetch…** to review the package update or open **Skills** to import a changed
skill. **Library differs** means the saved sandbox copy differs from the Library.
Review **Update sources and recreate** for profiles and providers, or use
**Settings → Skills** to change a sandbox's skills. Checks never change running
sandboxes or overwrite independent copies.

Open **Library → Profiles** or **Provider plugins** to install a trusted package
from a Git HTTPS/SSH URL or a local folder. Give it a Library name, optionally
choose a saved Git ref and enter its package subdirectory. **Browse source folder…**
uses the host-folder picker. Incomplete edits save as recoverable Library drafts;
switching pages keeps them. **Saved Library drafts** resumes an acknowledged save.

**Review package action** shows the exact source and operation. Apply fetches and
validates the package; review does not fetch or inspect new package files. A local
folder uses its current contents. Git uses the saved ref, or the current default
branch when none is saved. A profile can fetch an additional remote Git source
declared by its manifest. Manifest-selected host folders are not imported through
this reviewed operation. Use host Git sign-in; source fields cannot contain URL
credentials, query strings or fragments.

**Fetch update…** keeps the registered source, saved ref and subdirectory.
Built-in packages update with Factory. **Unregister…** requires typing the package
name and removes its Library registration. Downloaded and applied snapshots,
running sandboxes, project files, private homes and saved conversations are kept.
An existing sandbox adopts a newer package only through its explicit source-update
workflow.

Library operations appear in Jobs and keep their draft. If a submission reply is
lost, **Retry exact submission** returns the same job. If a worker dies without
confirming its effects, Jobs records an uncertain result and does not repeat it.
A changed registration or local source target requires a fresh review.
**System prompt add-ons** has its own Library area. **New add-on…** saves a name
and multiline instructions. **Edit…** keeps a recoverable private draft and shows
the complete current and proposed instructions before saving. **Remove…** shows
the saved instructions and requires typing the exact add-on name. Editing or
removing a Library entry keeps copies already assigned to sandboxes. Prompt-only
Library operations do not contact a container or model.

In sandbox **Settings → Custom system prompt add-on**, choose a saved Library
entry, keep the sandbox’s current copy, write custom instructions, or select
**No add-on**. Custom name and instructions stay in the draft when you switch
sources. Review shows the complete current and proposed text alongside changes
from other areas. Apply saves a separate sandbox copy after any configuration
changes. Prompt-only changes also work while stopped and do not replace the
container. Pi reads the new instructions on its next turn; other agents use them
when next opened. Copy settings keeps the source’s assigned copy. Changing or
removing a Library entry after review does not alter the reviewed snapshot.

**Skills → Add skills…** finds skills in a Git repository or local folder. Choose
**Find and validate skills**, then open the job's **View found skills** result.
Invalid skills show a validation error in **View details** and cannot be selected.
**Select this page** and **Clear this page** act on the valid skills on the current
page. Selections survive filtering and paging. Source edits and selections save as separate recoverable drafts.

**Review skill changes** shows each selected skill's source and current and
proposed version. Installation fetches the reviewed Git commit, or verifies the
reviewed local files and permissions, before saving only those selections.
**Find updates…** starts another discovery using the entry's saved source and
ref. Edit a pinned ref there if you want a different revision. **Remove…** requires
typing the skill name and removes only that exact Library entry. Existing sandbox
copies and source files are kept. Apply a Library version to a sandbox separately
through **Settings → Skills**.

An unconfirmed Library submission stays available above other pages, including
after a reload in the same browser tab. **Retry exact submission** checks the
same reviewed operation without replacing a newer form. **Check Jobs** opens its
saved outcome. Another Library action cannot be submitted until the earlier
submission is confirmed or explicitly refused before admission.

**AWS access** saves reusable host-profile, IAM role, region and permission choices.
Search the profile list or open a name for full role and permission details.
Choose **New AWS profile…**, or use a row's action menu for **Edit…** or
**Duplicate…**, then review the complete
grant before saving. Edits and recovered drafts keep the profile revision that
was opened; a concurrent edit requires reopening the current entry.

Saving a Library profile keeps the grants already assigned to sandboxes.
**Apply saved update…** lists sandboxes with an older saved copy. Select the
sandboxes, review each target and the complete saved grant, then apply. This
Library action updates prepared AWS connections. If a sandbox needs AWS tools,
a gateway change or a replacement, review its AWS connector in sandbox Settings.

Jobs retain each target’s result. A confirmed failure before execution leaves
independent targets eligible to continue. An uncertain execution stops the
remaining updates and keeps completed results. Inspect the diagnostic before
reviewing another update. Unreadable sandbox assignments are listed separately;
healthy profiles and drafts remain accessible.

Host AWS sign-in and credentials stay with the existing native AWS owners.
Library fields do not accept access keys or session tokens.

For Pi, open **More actions → Models**, or **Choose models** under Model Providers
in Settings. Choose an existing host-local, hosted or installed provider
connection. Search its saved catalogue and choose a default chat model. Azure
also needs the deployment name; AWS Bedrock can use an inference profile ID.
**Approval reviewer** selects a separate reviewer or **Use current chat model**.

An enabled custom adapter without managed inference has its own **Custom adapter
setup** section. **Review adapter setup → Apply model operation** runs the
sandbox's applied adapter with its saved settings. The adapter can contact its
configured service and change Pi's model configuration. After it reports ready,
reload Pi or FrostPi and choose its models there. Catalogue refresh and model
selection controls are reserved for connections that support those operations.
Your existing model-choice draft is kept when switching sources. If setup returns
offline, requires authentication or stops without confirmation, Jobs retains its
diagnostic and uncertain outcome; setup is never repeated automatically.

**Review model choice** shows the current and proposed choice before **Apply model
operation** starts a saved background job. The chat default applies to new
conversations; existing chats and project model overrides keep their choices.
**Reload saved list** reads the models Factory already knows about.
**Refresh from server…** lets you review and fetch the latest list without
sending a prompt. Reading a catalogue never starts a stopped sandbox.

Model choices save as private drafts, separately from settings edits. **Saved
model drafts** can resume a choice; after sandbox recreation, **Recover as new
draft** keeps the old draft and requires a fresh review. Changing the connection,
model metadata or default after review requires reviewing the current choice
again. A repeated Apply returns the original job instead of repeating its effects.
An interrupted operation whose effects cannot be confirmed remains uncertain
in Jobs, with its diagnostic and saved draft intact.

For a hosted model, **Review model test** shows the exact provider, model and any
Azure deployment or Bedrock profile. **Send test request** runs the existing short
test with “Reply with OK.”, a requested 64-token output limit and a 45-second
response deadline. The provider may charge, and its client may retry transient
errors. Factory records the outcome in Jobs; retrying a lost submission reply
returns that same job. It does not select the tested model or consume your draft.

Under **Settings → Model Providers → Voice input**, enable voice input and choose
the speech service. **Find speech models** reads its public metadata without
sending audio or credentials. Choose an advertised model or enter its ID directly.
Discovery errors and changes to the service keep the entered model ID; old results
cannot replace a newer service’s list. The model choice joins the ordinary saved
settings draft and combined review before Apply.

Connection and credential controls are described below. Catalogue, discovery and
selection controls do not send saved provider credentials to the browser or make
inference calls.

## Local, plugin and saved keys

Open **More actions → Provider keys**, or **Local, plugin and saved keys** from
Model connections. Choose **Assign key…**, then an already configured local server or provider plugin.
Its endpoint is read-only here. Choose a key saved for that exact provider and
endpoint, or enter a new API key. **Review assignment → Assign key** verifies the
key through the private companion. The first assignment can also refresh the
provider’s catalogue. Your running sandbox is kept.

To save a key without assigning it, enter the key and a name, then choose
**Review save on this computer → Save workstation key**. This stores it in the
system credential store without contacting its provider. An explicit replacement
removes the selected saved entry; other sandboxes keep their assigned copies.

**Review disconnection → Disconnect key** removes the selected sandbox’s key
after you type its provider ID. Its saved workstation entry is kept. A provider
used by the configured approval model must be changed there first. Hosted
providers use Model connections, including its voice and document-search checks.

**Saved keys on this computer** includes entries whose providers are no longer
configured. **Forget …** reviews the key’s name, provider and endpoint; type its
name to confirm. Forgetting removes only the workstation copy. Assigned sandbox
copies remain usable. The provider form, saved draft and any typed password stay
open, and both the saved-key list and endpoint-matched choices refresh when the
job finishes.

If the saved-key index cannot be read, the error explains which index needs
repair. You can still assign a newly entered key without remembering it. A locked
system credential store must be unlocked before using or saving its keys.

## Hosted model connections

Open **More actions → Model connections**, or **Manage connections** from Models
or Settings. Choose **Connect hosted provider…**, or **Edit** for a configured
connection. Choose its provider, endpoint or AWS region where
required, and enter credentials or choose a saved key for that exact provider
and endpoint. Leave password fields empty to keep the assigned credentials when
the connection settings are unchanged.

**Save entered key on this computer as** optionally saves a reusable API key in
the existing system credential store. **Replace a saved key** names the key to
replace; review shows both names. Other sandboxes keep their currently assigned
credentials. AWS IAM uses its separate access key, secret key and optional session
token fields. Bedrock credentials are stored for this sandbox only; workstation
key-saving controls are disabled for those authentication methods.
Only the selected credential source is used; changing authentication
methods keeps the other entered values in this form.

Connection fields save to a separate private draft. Password fields remain in
memory and are excluded from drafts, review records and job history. Leaving a
form with entered credentials offers **Keep editing** or **Leave without
passwords**; the latter keeps the nonsecret draft for recovery. Invalid or
incomplete endpoints are not acknowledged as saved. Complete an HTTPS endpoint
without embedded credentials or a query string, then choose **Retry saving**.

**Review connection** shows the provider, routing, credential choice and any
workstation key replacement. **Save connection** runs the existing
credential owner as a background job. It may contact the selected provider to
verify a key. Typed credentials go to the existing private companion and optional
system store; upstream keys are not written into the editor or browser storage.

**Review removal** identifies the connection and its current credential. Type
the provider ID and choose **Remove connection** to confirm. Connections used by approvals, voice input or document
search retain their existing removal checks. If a named assignment changes after
review, review the newer assignment before removing or replacing it.

A confirmed refusal keeps the form editable. An unknown result retains the same
submission for **Retry submission** and Jobs; it does not automatically start
another copy. Reopening Factory after a restart keeps the nonsecret draft, while
an unsubmitted credential review needs fresh password entry and review.

## Model requests

The requests bell opens the selected request. Its review shows all requested
changes together, with the agent’s reason separate from their effects and help.
Approve or reject that exact review; your own settings draft remains intact.
Requests needing additional setup link to Settings before approval.

Jobs distinguish completed changes from delivery of the result to the agent.
If a worker’s startup reply is lost, the job retains its recorded result or
reports uncertainty instead of repeating the operation. A delivery error includes
its cause. Reopen the request to check the receiver’s current status.

## Sandbox lifecycle

**More actions → Install system packages** opens a saved draft of Debian package
names. Separate names with spaces or commas. Review lists the normalized names
and APT's effects on the running workspace. Package scripts run as root inside
that container. Installed packages last until the container is replaced.
**Jobs → View details → Cancel package installation** can cancel preparation
before APT starts. If installation fails, check its diagnostic and the installed
packages before preparing another operation. Reopen the package form to recover
a draft or retry an unconfirmed submission.

**More actions → CLI commands** displays the native recipe for creating a copy
with the saved sandbox settings. Read the accompanying notes and use **Copy
commands** to copy the recipe to your clipboard. Run it in a host terminal when
you want to create the copy.

**More actions → Saved service data** lists recovery copies retained when a
profile service was replaced, removed or restored. Search the list and open a
copy's details for its source image, applied profile and volume locations.
Choose a copy to export one volume into a new host `.tar` file, or restore its
volumes into a service with matching storage keys. Restore stops that service,
keeps its current data as another recovery copy and checks the restored service
before committing. Other services and coding-agent sessions stay unchanged.
Review shows the exact saved copy, target and volume mapping. Drafts survive
navigation, and an unconfirmed submission can only retry its original job.

Choose **Start** or **Stop** beside a sandbox to review the operation and its
current containers. **More actions → Delete sandbox** lists the private data
that will be removed and requires typing the sandbox’s name. Host workspace
files, web drafts and job results are kept.

The review is tied to the sandbox instance, configuration and container identities.
If any changes before execution, review the current state again. Jobs retain the
result after deletion. If a worker stops without confirming completion, its steps
remain visible as uncertain; Factory does not repeat the action automatically.
Failed jobs include their cause and available worker diagnostics.

**Open** uses the sandbox's saved client. For a browser editor, its separate tab
shows a progress indicator while Factory starts the sandbox if needed and
prepares the editor. For a terminal client, Factory shows the command to run.
Jobs also offers **Open editor** when the browser editor is ready. Its fresh
paired link is checked against the ready container and is not saved in job history.

Jobs uses a searchable list with status icons and labels. Select **View details**
for progress, completed steps, diagnostics and results. Filtering or opening
details never repeats an operation; an uncertain result needs explicit review.

## Development

The packaged app includes its compiled assets, so users do not need Node.
Frontend source and its lockfile live in `ai_sandbox_factory/web_ui`:

```sh
npm ci --prefix ai_sandbox_factory/web_ui
npm run lint --prefix ai_sandbox_factory/web_ui
npm test --prefix ai_sandbox_factory/web_ui
npm run build --prefix ai_sandbox_factory/web_ui
```

Commit the resulting `ai_sandbox_factory/manager_assets` with source changes.
Rebuild assets after dependency updates. See [the implementation plan](web-application-plan.md)
for the remaining worker, recovery, parity and startup gates before general release.
