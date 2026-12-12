# Host platforms

[Windows](#windows) · [macOS](#macos) · [Linux](#linux) · [Local models](#linux-local-models)

Run `ai-sandbox-factory doctor` to check the tools Factory needs. Follow the
step shown, then choose **Check again** in the browser or **Refresh** in the
terminal manager. If you installed a new command, reopen the terminal first.

## Windows

Use Windows 11 with virtualization enabled and **Ubuntu 26.04 on WSL2**.
For the browser editor, allow at least 30 GB free on the drive holding Ubuntu.
We recommend 24 GB of system RAM.

1. In **PowerShell as Administrator**, install Ubuntu. Skip installation if you already have Ubuntu 26.04 on WSL2.

   ```powershell
   wsl --install -d Ubuntu-26.04
   wsl --update
   ```

2. Restart Windows if prompted. Open **Ubuntu** and create a regular Linux user.
   Run the following commands in Ubuntu as that user.

   ```sh
   sudo apt update
   sudo apt install podman passt uidmap git pipx
   pipx ensurepath
   pipx install git+https://github.com/kyuz0/ai-sandbox-factory.git
   mkdir -p ~/Projects
   ```

3. Reopen Ubuntu. Run `ai-sandbox-factory doctor`, then `ai-sandbox-factory --web-ui`.
   Choose **New sandbox** and a folder under `~/Projects`. The browser editor opens in Windows.

Use `ai-sandbox-factory` in Ubuntu for the terminal manager. Podman runs inside Ubuntu.
You can also select a Windows project under `/mnt/c/…` or paste a `C:\…` path.
If a build tool misses changes made in Windows, enable polling in that tool.

<details>
<summary>Keep sandboxes running after closing Ubuntu or allocate more memory</summary>

In PowerShell, open `notepad "$env:USERPROFILE\.wslconfig"`. Merge these entries
with your existing settings. The memory limit below assumes 24 GB of system RAM.

```ini
[general]
instanceIdleTimeout=-1

[wsl2]
memory=12GB
```

Save work in all WSL distributions first. Run `wsl --shutdown` in PowerShell,
then reopen Ubuntu. [WSL settings](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)

</details>

<details>
<summary>Connect to a model running on Windows or another computer</summary>

**Connect to models on this computer** refers to Ubuntu. Run your model or
SSH tunnel there, for example `ssh -N -L 8000:localhost:8000 MODEL_HOST`.
For a model running directly on Windows 11, add `networkingMode=mirrored` under
`[wsl2]` in `%UserProfile%\.wslconfig`. Save work in all WSL distributions,
run `wsl --shutdown` in PowerShell and reopen Ubuntu.

[WSL networking](https://learn.microsoft.com/en-us/windows/wsl/networking) · [Ubuntu installation](https://ubuntu.com/wsl/docs/latest/howto/install-ubuntu-wsl2/)

</details>

## macOS

Use an **Apple Silicon Mac with macOS 15 or later**, Podman Machine 5.6+, administrator access and
hardware virtualization. We recommend 16 GB RAM. Factory and Safari run on
your Mac. Podman Machine runs the Linux containers in a virtual machine.

1. Install [Homebrew](https://brew.sh/) if needed. Follow its Terminal instructions
   to put `brew` on your path.

2. In **Terminal**, install the tools and start Podman. If you have a Podman
   machine already, skip `machine init`. Start it only if it is stopped.

   ```sh
   brew install podman pipx git
   podman machine init --cpus 4 --memory 8192 --disk-size 60
   podman machine start
   pipx ensurepath
   mkdir -p ~/Projects
   ```

3. Open a new Terminal window and run

   ```sh
   pipx install git+https://github.com/kyuz0/ai-sandbox-factory.git
   ai-sandbox-factory doctor
   ai-sandbox-factory --web-ui
   ```

Choose **New sandbox** and a project under `~/Projects`. Keep additional folders
and sandbox state under your home directory so Podman can share them.
Run `ai-sandbox-factory` for the terminal manager.

<details>
<summary>Podman setup, disk space and file changes</summary>

After restarting your Mac, run `podman machine start`. Keep the connection rootless.

The example allocates four CPU cores, 8 GB RAM and a 60 GiB virtual disk.
Multiple image builds can fill that disk even when the Mac has space.
Use `podman machine list` to find its name, then run
`podman machine ssh NAME df -h /` with that name to check free space.
For a rented Mac, confirm the host supports running local Linux VMs.

The browser editor checks shared folders for edits every two seconds. Other
build tools may need polling too. **Connect to models on this computer** reaches
servers on the Mac.

[Podman installation](https://podman.io/docs/installation) · [Machine settings](https://docs.podman.io/en/stable/markdown/podman-machine-init.1.html) · [File watching](https://nodejs.org/api/fs.html#availability)

</details>

## Linux

Use rootless Podman 4.3 or later, Python 3.11 or later, Git and pipx.
On Ubuntu, run `sudo apt update && sudo apt install podman uidmap passt git pipx`.
On Fedora, run `sudo dnf install podman passt git pipx`.
Run Factory as your regular user.
[Install Factory](../README.md#install).

## Windows and macOS

Update Factory with `pipx upgrade ai-sandbox-factory` in Ubuntu or Mac Terminal.
See [hosted models](providers.md#hosted-services) for provider setup.

## Linux local models

Connecting to a model on the Linux host (including WSL) requires passt/pasta
`2024_08_21.1d6142f` or newer, or a distribution backport providing
`--map-host-loopback`. Factory checks the helper before starting the sandbox.
This requirement does not apply when local-model access is disabled and you use
OpenRouter or another hosted provider.

Check support with `pasta --help 2>&1 | grep -- --map-host-loopback`. On Ubuntu,
try `sudo apt update && sudo apt install --only-upgrade passt`. If the distribution
still supplies an older version, disable **Connect to models on this computer** for
hosted-provider use, or install a supported passt package for local models.

[Upstream release](https://passt.top/passt/tag/?h=2024_08_21.1d6142f).

## Browser access and advisors

On WSL and macOS, each editor gets a separate `sbx-….localhost` name and listens
on `127.0.0.1`. Keep this generated name in the browser address: it separates
sandbox cookies and is checked on every request. Linux retains its individual
`127.x.x.x` addresses. Passwords and HTTPS are configured in **Settings → Editor**.

Use **Settings → Advisors (Codex/Claude/Antigravity)** to sign in for each advisor. On Windows, Factory
can copy sign-ins from apps you’ve configured in WSL. For a sign-in from a
Windows app, use the advisor’s sign-in button instead. On macOS, use that button
for Claude or Antigravity accounts stored in Keychain. Factory can copy a Codex
sign-in stored in a file.
