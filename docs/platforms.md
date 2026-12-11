# Host platforms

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

## Windows and macOS

The manager runs in WSL2 on Windows and natively on macOS with Podman Machine.
Both run the same Linux containers as the Linux installation.

## Windows

Use Windows 11 with virtualization enabled. For browser-enabled sandboxes, the
recommended setup is 24 GB RAM and at least 30 GB free on the drive holding Ubuntu.

In **PowerShell as Administrator**:

```powershell
wsl --install Ubuntu-26.04
wsl --update
```

Restart Windows if prompted. Open Ubuntu and create your Linux username and password.

In PowerShell, open `notepad "$env:USERPROFILE\.wslconfig"` and add:

```ini
[general]
instanceIdleTimeout=-1

[wsl2]
memory=12GB
```

This keeps background containers running after you close the terminal and gives
WSL 12 GB RAM. Merge these entries if the file already exists. Run `wsl --shutdown`
from PowerShell, then reopen Ubuntu. See [WSL settings](https://learn.microsoft.com/en-us/windows/wsl/wsl-config).

Inside **Ubuntu**:

```sh
sudo apt update
sudo apt install podman passt uidmap git pipx
pipx ensurepath
pipx install git+https://github.com/kyuz0/ai-sandbox-factory.git
mkdir -p ~/Projects
```

Reopen Ubuntu, then run `ai-sandbox-factory`. Choose **New sandbox**, a folder
under `~/Projects`, then **Create and start sandbox**. The editor opens in your Windows
browser. Pi CLI runs in the Ubuntu terminal. Update with
`pipx upgrade ai-sandbox-factory`.

Use Linux Podman inside Ubuntu; Docker Desktop and Windows Podman Machine are
not required. Projects under `~/Projects` have normal Linux permissions and file
watching. You can also select a Windows project through `/mnt/c/...` or paste a
`C:\...` path; use polling if a build tool needs to detect edits by Windows apps.

For OpenRouter, Azure, Bedrock or Together, use **Settings → Model Providers**; see
[model setup](providers.md#hosted-services).

**Connect to models on this computer** refers to WSL. Run the model there, or create
its SSH tunnel there, for example `ssh -N -L 8000:localhost:8000 MODEL_HOST`.
For a model running directly on Windows, Windows 11 mirrored networking lets WSL
reach Windows through localhost. Add `networkingMode=mirrored` to the existing
`[wsl2]` section in `%UserProfile%\.wslconfig`, then run `wsl --shutdown` from
PowerShell and reopen Ubuntu.

This restarts all WSL distributions. See [Microsoft’s WSL networking guide](https://learn.microsoft.com/en-us/windows/wsl/networking)
and [Ubuntu’s installation guide](https://ubuntu.com/wsl/docs/latest/howto/install-ubuntu-wsl2/).

## macOS

You need an Apple Silicon Mac with macOS 15 or newer and administrator access.
16 GB RAM is recommended for the setup below. Safari works with the browser editor.

1. **Install Homebrew**, if you do not already have it. In Terminal, run the
   [official installer](https://docs.brew.sh/Installation) and follow its prompts:

   ```sh
   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
   eval "$(/opt/homebrew/bin/brew shellenv)"
   ```

2. **Install the tools and start Podman.** Homebrew installs a supported Python
   with pipx. The machine below uses four CPU cores, 8 GB RAM and a 60 GB virtual
   disk. Skip `machine init` if you already have a machine; keep its rootless connection.

   ```sh
   brew install podman pipx git
   podman machine init --cpus 4 --memory 8192 --disk-size 60
   podman machine start
   pipx ensurepath
   mkdir -p ~/Projects
   ```

3. **Open a new Terminal window**, then install and check Factory:

   ```sh
   pipx install git+https://github.com/kyuz0/ai-sandbox-factory.git
   ai-sandbox-factory doctor
   ai-sandbox-factory
   ```

Choose **New sandbox**, a project folder under `~/Projects`, then **Create and
start sandbox**. To use the experimental browser manager instead, run
`ai-sandbox-factory --web-ui`.

Factory checks for missing tools and an unavailable Podman Machine. Follow the
commands it shows, then choose **Refresh** in the terminal manager or **Check
again** in the browser. `ai-sandbox-factory doctor` runs the same checks without
opening either manager. It does not install software or change your machine.

Keep workspaces, additional folders and sandbox state under your Mac home
directory, which the default machine shares. Allow additional RAM for models
running on the Mac. See [Podman installation](https://podman.io/docs/installation)
and [machine settings](https://docs.podman.io/en/stable/markdown/podman-machine-init.1.html).

For a rented Mac, confirm that local Linux virtual machines are supported before
paying. Administrator access alone does not establish this: Podman Machine needs
working hardware virtualization. A physical Apple Silicon Mac avoids needing
nested virtualization inside a hosted macOS VM.

The browser editor checks shared folders for file changes every two seconds,
so edits by Mac applications appear without reloading the editor. Other build
tools may need their own polling option: native file-watch events may not cross
the VM share. See [Node's file-watching caveats](https://nodejs.org/api/fs.html#availability).

After restarting your Mac, run `podman machine start` before opening the manager.
To update Factory, run `pipx upgrade ai-sandbox-factory`.

**Connect to models on this computer** reaches model servers on the Mac. For
OpenRouter or a custom endpoint, follow [model setup](providers.md#hosted-services).
Apple Silicon runs native ARM64 containers, including the editor and Chromium.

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
