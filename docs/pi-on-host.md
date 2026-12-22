# Pi on Linux

Use your normal account with Node.js LTS and npm. On Fedora or Ubuntu the installer uses sudo for missing system tools. Bun and Pi install under your account.

1. Close Pi. Paste **Install** into Bash. If you start in `~`, it opens `~/pi-work` for you. You can rerun it after an interrupted install.
2. Run `pi` from your project. Starting in `~` disables automatic review because the workspace contains its own security policy. In a new terminal, use `cd ~/pi-work && pi` or open your own project first.
3. If Pi says **No models available**, enter these commands in Pi using your server’s port. For a hosted model, use `/login` then `/model`.

   ```text
   /local-models ports 8000
   /local-models refresh
   /model
   ```

4. Select the model and ask Pi to run `printf 'pi-ready\n'` with Bash. Look for a review decision and `pi-ready`. If you see **Permission Required** after an interrupted install, close Pi and rerun **Install**.

<details>
<summary><strong>Install</strong> · Copy this block once</summary>

```bash
export PATH="$HOME/.local/bin:$PATH"
if [[ "$PWD" -ef "$HOME" ]]; then
  mkdir -p "$HOME/pi-work" && cd "$HOME/pi-work"
fi
(
  set -eu
  umask 077
  missing=()
  for pair in git:git bwrap:bubblewrap socat:socat rg:ripgrep unzip:unzip; do
    command -v "${pair%:*}" >/dev/null || missing+=("${pair#*:}")
  done
  command -v fd >/dev/null || command -v fdfind >/dev/null || missing+=(fd-find)
  if (( ${#missing[@]} )); then
    if command -v dnf >/dev/null; then sudo dnf install "${missing[@]}"
    elif command -v apt >/dev/null; then sudo apt install "${missing[@]}"
    else echo "Install ${missing[*]} and rerun."; exit 1; fi
  fi
  command -v pi >/dev/null || npm install -g --prefix "$HOME/.local" --ignore-scripts @earendil-works/pi-coding-agent
  pi install git:github.com/kyuz0/pi-local-model-manager
  agent="$HOME/.pi/agent"
  addon() {
    [ -d "$agent/$1/.git" ] || git clone --depth 1 "https://github.com/$2.git" "$agent/$1"
  }
  addon host-security kyuz0/pi-packages
  npm ci --prefix "$agent/host-security" --ignore-scripts --no-audit --no-fund
  pkgs="$agent/host-security/packages"
  pi install "$pkgs/pi-auto-review"
  pi install npm:@gotgenes/pi-permission-system
  pi install "$pkgs/pi-reviewed-escalation"
  pi install "$pkgs/pi-sandbox"
  pi install "$pkgs/pi-session-schedule"
  pi install npm:@ethanthoma/pi-goal
  pi install npm:pi-compaction-recall

  mkdir -p "$agent"/extensions/{pi-auto-review,pi-permission-system,pi-sandbox}
  defaults() {
    file="$agent/extensions/$1.json"
    if [ -e "$file" ]; then echo "Kept $file"; else echo "$2" > "$file"; fi
  }
  defaults pi-auto-review/config '{"model":"current","reasoning":"low","interactionMode":"automatic","trustedQuestionTools":["ask_user_question"]}'
  defaults pi-permission-system/config '{"authorizerChain":["pi-auto-review"],"permission":{"*":"ask","read":"allow","bash":"ask","bash_escalate":"allow","external_directory":"ask","ask_user_question":"allow"}}'
  defaults pi-sandbox/config '{"filesystem":{"credentialRoots":[],"protectCommonCredentialFiles":true},"subagents":{"provider":"off"}}'
  defaults compaction-recall '{"mode":"lite"}'

  addon host-questions kyuz0/rpiv-mono
  addon host-titles jmfederico/pi-web
  q="$agent/host-questions/packages/rpiv-ask-user-question"
  mkdir -p "$q/node_modules/@juicesharp"
  [ -e "$q/node_modules/@juicesharp/rpiv-config" ] || ln -s ../../../rpiv-config "$q/node_modules/@juicesharp/rpiv-config"
  pi install "$q"
  pi install "$agent/host-titles/pi-packages/session-naming"

  bun --version >/dev/null 2>&1 || npm install -g --prefix "$HOME/.local" --allow-scripts=bun bun
  pi install npm:betterwright
  "$agent/npm/node_modules/.bin/betterwright" setup
)
```

</details>

## Defaults and controls

| Feature | How to use it |
| --- | --- |
| Approver | Uses the current model automatically. Use `/auto-review-settings` for this chat. For a permanent choice, set `model` to `provider/model-id` in `~/.pi/agent/extensions/pi-auto-review/config.json`. Inspect rules with `/permission-system:rules`. Ordinary Bash is sandboxed. Approved `bash_escalate` commands run as you on the host. |
| Local models | `/local-models preview` shows changes. Use `/local-models ports 8000,8080` for multiple servers, then refresh. |
| Betterwright | Ask Pi to open a page and read its title. Use `/browser-visibility visible` to watch. |
| Context recall | Lite mode lets Pi search and expand earlier messages after compaction. Set `mode` to `full` in `~/.pi/agent/extensions/compaction-recall.json` for automatic hints. |
| Goals and scheduling | `/goal <task>` starts a goal. `/goal pause` pauses it. Use `/schedule-prompt` for this session. |
| Questions and titles | Forms appear when Pi asks a question. Titles use the current model automatically. |

**Kept** means Pi already has that configuration file. To change it, edit the matching settings above in that file and restart Pi.
