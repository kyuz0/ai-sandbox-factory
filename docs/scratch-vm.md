# Scratch VM

Use a scratch VM when a build needs root, its own Docker daemon, or a clean machine.
Scratch VM is off by default. Ordinary installation, upgrades and sandbox creation
need no VM tools. When off, Factory skips the VM’s SSH mounts and agent permissions.
Each sandbox can have one VM. Nothing boots until you or the agent explicitly
request it. Factory runs the VM on the host. The agent gets root **inside the guest**.

## Set up the Linux host

Run `ai-sandbox-factory scratch doctor` on the Factory host. It checks the
registered provider without installing anything. Use `--json` for automation.
An unsupported host has no matching provider. A provider marked `not_ready`
lists the prerequisites to fix. Run the check again after making changes.
A ready result covers host prerequisites. Factory checks available disk,
memory and the running parent sandbox when you request the VM.

The bundled Microsandbox provider supports native Linux on x86_64 and aarch64.
There is no bundled provider for macOS, Windows or WSL.

Use native Linux with KVM, a working Factory engine, OpenSSH, `ip` and `taskset`.
Your user needs read and write access to `/dev/kvm`. Install the optional
`scratch` extra with Factory, or install the pinned
[Microsandbox CLI](https://pypi.org/project/microsandbox/0.8.7/) separately on the host.

```sh
pipx install microsandbox==0.8.7
msb --version
test -r /dev/kvm && test -w /dev/kvm
```

The first creation builds the Alpine Linux guest from the pinned Docker image.
The host needs registry and package access for this step. The VM has Docker
Engine, BuildKit, Compose and curl. Keep your normal host engine. The VM uses
its own Docker socket. Use a fresh Factory sandbox or update the main agent sandbox
to install the private SSH link and request helper.

## Find a VM and open a shell

Open **Scratch VMs** in the web or terminal manager. Filter by parent sandbox
and choose **Manage** to check settings, start or stop a VM, or review changes.
For a running VM, choose **SSH shell** in the terminal manager or **Copy SSH
command** in the web manager and run it in a terminal on the Factory host.
The command uses the running VM’s private SSH connection. The terminal
does not need Microsandbox on its search path to open a shell.

```sh
ai-sandbox-factory scratch list
ai-sandbox-factory scratch ssh dev
```

## Preview a website

In FrostPi, ask the agent to show the site and open the live viewer link.
In Hermes Webapp, ask for a screenshot in the preview pane. Its browser
tools can interact with the live app, but the pane runs on your computer
and cannot reach the sandbox’s loopback address.

To preview a site from the sandbox,
run `/run/factory-scratch/preview 8080` in the **main sandbox terminal**.
Use the HTTP port where the app listens inside the VM. Open the returned
address in the sandbox browser. The preview stays on the sandbox’s loopback
interface and has no time limit. Stopping, resetting or deleting the VM closes
the preview. After a restart, run the command again and open the new address.
No workspace port or internet grant is
needed. For Compose, publish the web service to the VM’s loopback interface
(for example `127.0.0.1:8080:80`) and keep the database internal.

## Simple setup

Expand **Access → Scratch VM** and turn on **Enable Scratch VM**.
Leave **Allow create, start and stop without asking** off to review every
request, or allow the agent to create, start and stop its VM without asking.
Reset, delete, resizing and network changes still need approval with this preset.
The web switch lets you restrict the guest further. Turning it on never adds a
website to the sandbox. The VM starts only when requested.

**Review** shows changed permissions. Switching to Simple preserves custom
actions, ports and limits from Expert. **Use saved setup…** starts with fresh
VM permissions and never reuses a disk.

## Start with owner approval

1. Open **Settings → Resources & environment → Scratch VM** and turn on **Enable Scratch VM**. Leave **Allow agent-managed lifecycle** off to review every request. You can also set the permissions during creation.
2. Review and save. Adding or removing the SSH link replaces the main container and interrupts active tasks. Changing VM permissions alone keeps it running. Choose **Create or manage VM…** and review **Create VM**. The parent sandbox must be running.
3. In a sandbox terminal, run `ssh scratch`. Use `/work` for builds. Transfer files explicitly, for example `scp -O main.py scratch:/work/`. Copy valuable outputs back before a reset.

The VM has no mount of the project, host home or credentials. Microsandbox provides a private runtime mount for its own services. Use existing Git or SSH grants in the main sandbox. The guest does not inherit them.

## Choose what the agent can do

**Allow agent-managed lifecycle** initially selects Create, Start, Stop, Reset and Delete. Use **Choose actions** to require review for any of them. A background Factory process handles permitted requests while the sandbox runs. Unapproved actions stay in **Requests** for owner review. The [agent request format](settings-requests.md#scratch-vm-requests) uses a fresh revision for every change.

| Action | Effect |
|---|---|
| Create | Start a new VM in an empty slot. |
| Stop | Release compute and keep the disk. Stop the parent to stop both. |
| Start | Boot the saved disk. Starting the parent leaves its VM stopped. |
| Reset | Replace the guest with a fresh one. **Erases the old disk.** |
| Delete | **Erase the guest and its disk.** Keep the sandbox and its permissions. |

Deleting the parent sandbox also deletes its VM. A copy or export excludes the VM, credentials and delegated permissions. Stopping, resetting or deleting the VM automatically closes its SSH sessions and site previews. Root access allows the agent to change or remove files inside the guest even if Reset and Delete require review.

**VM limits** apply to every creation. The suggested size is 2 vCPUs, 2 GiB RAM and 16 GiB disk, or 1 vCPU, 2 GiB RAM and 12 GiB disk on smaller hosts. Factory checks CPU, available memory and free disk space before starting. Leave room for both disks during reset and growth.

The agent can request a different size when the workload calls for it. Size changes always require owner review. Before creation, approval only saves the size. It allocates no disk. To resize an existing VM, stop it first and open **VM status and actions… → Resize VM**. An existing disk can grow but cannot shrink.

## Network

**Network** sets the maximum. Use **Connections** on a VM to temporarily narrow access. Changes stay in effect across Stop, Reset and Delete. If you delegate network changes, the agent can request restoration within those limits. Adding another destination to the sandbox still needs a separate grant.

- **Internet** uses the same gateway and website list as the sandbox. Select **Developer sites** for Docker Hub and npm. HTTP uses port 80 and HTTPS uses CONNECT on port 443. Even with an unrestricted parent, the guest has no direct internet, DNS, LAN or host-network route. Select **Off** to close the web path.
- **Workspace ports** lets the guest reach selected TCP services on the main sandbox, for example `http://workspace:3000`. Leave empty for SSH only. Web apps and databases running together inside the VM need no workspace ports. Each port grants access to whichever process listens there. A permitted application or an SSH user can relay data. For an offline task, restrict the parent and its services too.
- Use proxy-aware clients. For Docker pulls, allow the registry, authentication and any blob hosts used by the registry. Package indexes can redirect to a separate mirror. Check [network settings](web-access.md#network-access) before adding a host.

## CLI

Use `--scratch-lifecycle none` at sandbox creation for a VM that requires approval
for every action. Omit the Scratch flags to leave it off. For an existing sandbox,
`scratch configure` enables the link after review. Use `--enabled off` to remove it
after deleting the guest. Turning the link off never deletes an existing disk.

```sh
ai-sandbox-factory scratch status dev
ai-sandbox-factory scratch configure dev --allow create,start,stop --service workspace:3000
ai-sandbox-factory scratch apply dev --review REVIEW_ID
ai-sandbox-factory scratch create dev
ai-sandbox-factory exec dev -- ssh scratch docker compose version
ai-sandbox-factory scratch network dev --internet off
ai-sandbox-factory scratch stop dev
ai-sandbox-factory scratch resize dev --disk-gib 20
```

Use the review ID printed by Configure, Resize, Reset, Recover or Delete. An edited policy or changed VM invalidates the review. Add `--preview` to review other actions first. For creation use `--scratch-lifecycle create,start,stop`, or supply `--scratch-vm` with a JSON policy. For example, `'{"allow":["start","stop"],"internet":false,"ports":[3000]}'` permits automatic Start and Stop and limits outgoing connections to the specified workspace service.

If Factory reports an interrupted operation, check `scratch status` first. Use `scratch recover` to reconcile the slot and close access. Recovery may discard unpublished staging data or finish retiring a disk from an approved reset. It does not repeat an interrupted delete. Review the resulting state before requesting another action.

## Host adapters

`scratch.Driver` defines the host operations. Factory loads the registered provider for the host system and architecture on demand. Only Linux with Microsandbox ships today. macOS, Windows and WSL have no bundled provider.

Register a trusted adapter in `host_platform.SCRATCH_PROVIDERS` with its system, architectures, driver, setup link and guest description. The driver reports CPU and memory capacity, free space on the VM storage volume and public host addresses to exclude from guest web access. It supplies both passive setup hints and an explicit readiness probe.

The adapter owns the disk, boot, recovery and private connections. It must provide the sandbox's `ssh scratch` and preview commands, enforce the same network rules and close connections on stop or removal. The Microsandbox relay is specific to that driver. Reuse the shared lifecycle and interface tests and verify the actual hypervisor, storage, SSH, preview and network isolation on each supported host.
