# Scratch VM

Use a scratch VM to build or test software with root access and Docker Compose.
Each sandbox can have one VM. It starts only when you or the agent request it.

## Set up the Linux host

Scratch requires native Linux (x86_64 or aarch64) with KVM. Other Factory
features work without it. macOS, Windows and WSL have no Scratch driver yet.

1. Run `ai-sandbox-factory scratch doctor` on the computer running Factory.
2. Follow the setup instructions it prints. If Microsandbox is missing, run
   `pipx install microsandbox==0.8.7` and reopen Factory.
3. Run the check again. Factory also checks free disk space and memory when you create the VM.

The first build downloads an Alpine image and packages. Your host needs
access to the registry and package mirrors.

## Enable Scratch VM

- **New sandbox** — Open **Access → Scratch VM**.
- **Existing sandbox** — Open **Settings → Resources & environment → Scratch VM**.
  Save active work first. Enabling or disabling Scratch replaces the main
  container and interrupts running tasks.

Turn on **Enable Scratch VM**, review the changes and save. Start the sandbox,
then ask the agent to create a VM or choose **Create or manage VM…** in Settings.

Factory asks before each action by default. In Simple setup you can allow
the agent to create, start and stop the VM. For individual permissions, sizes
and network limits, open **Expert → Resources & environment → Scratch VM**.

## Find a VM and open a shell

Open **Scratch VMs** and select the sandbox. Choose **Manage** to start a
stopped VM. When it’s ready, choose the command for your terminal.

| Where you are | What to do |
| --- | --- |
| Main sandbox | Run `ssh scratch`. |
| Factory host | Run `ai-sandbox-factory scratch ssh dev`, replacing `dev` with the sandbox name. |
| Web manager | Choose **Copy SSH command** and run it on the Factory host. |
| Terminal manager | Choose **SSH shell**. |

The VM has its own files. To copy a file from the main sandbox into the VM,
run `scp -O main.py scratch:/work/`. Copy work you want to keep back to the
sandbox. The VM does not inherit your project mounts or Git credentials.

## Preview a website

In FrostPi, ask the agent to show the site and open the viewer link.
In Hermes Webapp, ask for a screenshot. The preview pane runs on your
device and can’t open an address local to the sandbox.

To open the site yourself, follow these steps.

1. Run the app in the VM. For Docker Compose, publish its HTTP port inside
   the VM, for example `127.0.0.1:8080:80`.
2. Run `/run/factory-scratch/preview 8080` in the **main sandbox**. Substitute
   the port the app uses inside the VM.
3. Open the returned address in the **sandbox browser**.

The preview works with Internet off. It has no time limit. After stopping,
resetting or deleting the VM, the old address no longer works.

## Choose what the agent can do

In Expert settings, open **Choose actions**. Select **Allow** for actions
the agent can perform without asking. **Allow all** includes reset and delete.

| Action | What happens |
| --- | --- |
| Create | Factory starts a new VM. |
| Stop | The VM shuts down and keeps its disk. |
| Start | The VM starts with its saved disk. |
| Reset | **Erases the disk** and starts a fresh VM. |
| Delete | **Erases the VM and its disk.** The sandbox stays. |

**Deleting the sandbox also erases its VM and disk.** Stopping the sandbox
stops its VM. Start the VM separately when you need it again. Stop, reset
and delete close open SSH sessions and previews automatically.

The agent runs as root in the VM and can remove files there even if you
require approval for reset and delete. Copying or exporting sandbox settings
doesn’t copy the VM or its permissions.

### Change the size

Open **VM limits** to set the initial size. To change it later, stop the VM
and choose **Resize VM**. The disk can grow but cannot shrink. The agent can
request a different size. You always review size changes.

## Network

**Internet** controls which websites the VM can reach. The sandbox’s web
rules apply. Select **Developer sites** for Docker Hub and npm. Turning
Internet off leaves `ssh scratch` and site previews available.

**Workspace ports** lets apps in the VM connect to services in the main
sandbox. For example, enter `3000` to let the VM open `http://workspace:3000`.
Leave this blank if the app and its database both run inside the VM.

Use **Settings** to set the limits. Use **Connections** on a VM to restrict
access further. Those choices persist across stops, resets and deletion.
The agent can change connections within your limits only if you allow it.

<details>
<summary>How the VM reaches websites</summary>

The VM uses the sandbox gateway for HTTP on port 80 and HTTPS on port 443,
even if the sandbox has unrestricted networking. The VM has no direct route
to the internet, local network or host. A service you share can relay traffic.
For offline work, also check the sandbox’s own access.

Use clients that support an HTTP proxy. A registry or package index may
redirect to another server. Check [network settings](web-access.md#network-access)
if a download fails.

</details>

## CLI

Replace `dev` with your sandbox name. Run these commands on the Factory host.

```sh
ai-sandbox-factory scratch list
ai-sandbox-factory scratch status dev
ai-sandbox-factory scratch configure dev --allow create,start,stop
```

Check the proposed permissions and run the printed `scratch apply` command.
With the sandbox running, create the VM and connect to it.

```sh
ai-sandbox-factory scratch create dev
ai-sandbox-factory scratch ssh dev
```

To disable web access, stop the VM and review a disk increase, run the
following commands on the host.

```sh
ai-sandbox-factory scratch network dev --internet off
ai-sandbox-factory scratch stop dev
ai-sandbox-factory scratch resize dev --disk-gib 20
```

Configure, resize, reset, recover and delete require a review. For other
actions add `--preview` to review first. If the VM changes, review again.

## If an operation fails

Check `ai-sandbox-factory scratch status dev`. If Factory reports an
interrupted operation, run `ai-sandbox-factory scratch recover dev` and
review what it will do. Recovery may stop the VM, discard an unfinished
VM or finish removing the old disk after an approved reset. It does not
repeat an interrupted delete.

For agent requests, see the [request format](settings-requests.md#scratch-vm-requests).
