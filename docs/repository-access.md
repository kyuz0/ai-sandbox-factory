# Repository access

Use **Review sandbox → Connectors → SSH & Git** during creation, or
**Settings → Connectors → SSH & Git** later.
Choose the repository and its access; the agent gets the matching Git remote and
instructions. Tokens and SSH private keys stay in credential companions.

| Access | Factory provides | Git host controls |
| --- | --- | --- |
| HTTPS · Read only | Clone/fetch and request, issue and CI reads. Rejects pushes and API changes. | Which repository data the token can read. |
| HTTPS · Contribute | Git pushes, pull/merge requests and CI reads; optional issue changes. | Branches, tags, force pushes, merging, and the token's permissions. |
| SSH key | SSH and Git through configured destinations. One key per sandbox. | The key's account or deploy-key permissions. |

The recommended contribution setup is a separate agent identity or project token,
with protected main/release branches and topic branches named `ai-*`. The prefix
is guidance for the agent; server rules enforce branch permissions.

## Connect with a token

1. Choose **Add repository…**, enter its HTTPS project URL and choose **Read only**
   or **Contribute**. Choose GitHub or GitLab for a self-hosted service. Save, then
   apply the connection. The main agent sandbox keeps running when only these
   repository settings change.
2. Create the token using the hosting service's steps below. Open **Token…** to
   save it privately. In the browser, expand **Repository tokens** and run the
   matching command on your computer; the token never enters a settings draft.
3. Ask the agent to work in the repository. It can clone with
   `git clone factory::https://github.com/OWNER/PROJECT.git` and use `sandbox-repo`
   for the enabled repository API operations. With Pi's inner command sandbox,
   these commands use `bash_escalate`; approvals must be enabled.

![Choosing repository access](git-repositories.png)

### GitHub token

Open your profile picture → **Settings → Developer settings → Personal access
tokens → Fine-grained tokens → Generate new token**. Select the repository owner, an expiry, and only
the repositories intended for this sandbox. Grant these repository permissions:

| Permission | Read only | Contribute |
| --- | --- | --- |
| Contents | Read | Read/write |
| Pull requests | Read | Read/write |
| Actions, Commit statuses | Read | Read |
| Issues | Read | Read, or read/write if **Create and update issues** is enabled |

A fine-grained token must come from the repository's owner or a member of its
organization. For a separate agent account, give it organization membership and
access to only the intended repositories. Outside/repository collaborators need
a classic token with `repo` scope instead. That token follows the account's
repository access; Factory still binds each connection to its selected project.
Your own token also inherits your branch-rule bypass rights.

Fine-grained personal tokens cannot read the Checks API. Use Actions runs/jobs
and commit statuses for CI; the check-run route also accepts suitable classic
or GitHub App tokens. See [GitHub's token limitations](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#fine-grained-personal-access-tokens-limitations).

Add Workflows write permission only if the agent should change Actions workflow
files. Organization approval may be required. Protect branches and tags separately:
Contents write can authorize merging when the server's rules permit it.

[GitHub's token setup](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

### GitLab token

Open the project's **Settings → Access tokens**. Give the token a name, an expiry
and select **Reporter** with `read_repository` and `read_api` for Read only, or
**Developer** with `api` for Contribute. On GitLab, `api` covers Git pushes and API
changes. Configure branch and tag protection
before granting write access. GitLab.com project tokens require Premium or Ultimate; self-managed and Dedicated
instances support them on every license. A dedicated bot's access token is an alternative; give that bot
membership only where it is needed. On GitLab versions offering fine-grained
personal tokens, select the matching repository and API operations instead.

[GitLab project tokens](https://docs.gitlab.com/user/project/settings/project_access_tokens/) ·
[Fine-grained token permissions](https://docs.gitlab.com/auth/tokens/fine_grained_access_tokens/)

### Tokens, sharing and removal

Each sandbox has its own private token volume. Tokens are never included in
settings exports, profiles or sandbox copies. Set them up for the recipient
sandbox separately. Removing a connection stops new requests; accepted transfers
can finish. Its token stays saved until **Saved tokens… → Forget token…**, the
host CLI's forget command, or sandbox deletion. Re-adding the same project can
reuse that token. “Saved” does not mean a token is valid or has every permission.
Rotate or revoke it on the Git host when access should end.

### Use the CLI

Save this as `repositories.json`:

```json
[
  {"url": "https://github.com/OWNER/PROJECT", "mode": "contribute"}
]
```

For a self-hosted service include `"forge": "github"` or `"forge": "gitlab"`.
Optional `branch_prefix` defaults to `ai-`; `issues` defaults to false.

```sh
ai-sandbox-factory create development --workspace "$PWD" --repositories-file repositories.json --start
ai-sandbox-factory repository-login development https://github.com/OWNER/PROJECT
```

For an existing sandbox, use `update development --settings-file settings.json`.
Its JSON object contains a `repositories` array with every connection to keep.
Use `--preview` first to review the effect. An older sandbox missing the helper
needs **Update sources and recreate…**, or `ai-sandbox-factory recreate development`,
first. This restarts its processes and preserves workspace files and saved chats.
Factory identifies a missing helper before changing repository access.

`repository-login NAME URL --token-stdin` accepts automation input without putting
the token in command arguments. Creation also accepts `repository_tokens` in the
existing `--secrets-stdin` JSON, keyed by configured project URL. It requires
`--start`. Never put token values in the public creation/settings file.

```sh
ai-sandbox-factory repository-tokens development
ai-sandbox-factory repository-login development https://github.com/OWNER/PROJECT --forget
ai-sandbox-factory repository-tokens development --forget SAVED_TOKEN_ID
```

The list includes removed connections and save dates; use its ID to forget an
inactive token. Token setup and removal work with a stopped sandbox without
starting its workspace.

### Git and repository API commands

Inside the sandbox, `sandbox-repo list` lists connections and `sandbox-repo --repo
URL help` lists their supported requests. With one connection, `--repo` is optional.
Use the provider's relative API paths and a JSON body file for changes:

```sh
sandbox-repo GET pulls
sandbox-repo POST pulls --data-file request.json
sandbox-repo --repo https://gitlab.com/GROUP/PROJECT GET merge_requests
```

Requests stay bound to the selected project. The companion supplies the token;
it provides no arbitrary authenticated proxy, merge/approval endpoint or account
settings API. Server permissions still apply, including GitLab quick actions
and Git push options. API errors retain the upstream status, cause and request
ID while removing managed token values. Git LFS uses a separate protocol and is
not carried by the `factory::` Git transport.

The agent's guidance covers topic branches, relevant tests, requests for review
and following CI. It describes changes in plain language: what changed, why and
test results. It leaves approval and merging to the user unless instructed
otherwise. User instructions and project contribution rules take precedence
within the granted permissions.

## Use your existing GitHub SSH key

Open **How to set up SSH & Git** in the terminal setup form for the full guide.
Choose **Add GitHub** to fill in the destination, then supply GitHub's verified
host key under **Trusted SSH host keys**. Review and apply the destination before
opening **SSH key** to import and unlock your existing private key. Select the
private file, such as `~/.ssh/id_ed25519`, rather than its `.pub` file.

An account key lets the sandbox use every repository your GitHub account allows.
You do not need to add each repository. To give access to only one repository,
use a separate deploy key as described below. Adding a URL does not restrict an
account key's permissions. Each sandbox keeps one key in its SSH companion;
importing a key replaces that sandbox's saved key.

![SSH setup help](ssh-access-help.png)

## Read-only SSH repository

![Adding an SSH repository and choosing its alias](git-repository.png)

1. Choose **Add SSH repository…**, enter its HTTPS project URL and **Add destination**.
   This supports GitHub, GitLab.com and self-hosted GitLab.
2. Under **Trusted SSH host keys**, select a `known_hosts` file containing that server’s
   verified SSH host key. Choose **Apply**. This restarts the sandbox’s processes.
3. Reopen **SSH & Git → SSH key** and choose **Generate repository key**.
   Choose **Copy public key**. Generation refuses to replace an existing key;
   use a separate sandbox if this one already holds your account key.
4. In GitHub, open the repository’s **Settings → Deploy keys → Add deploy key**.
   Paste the public key and leave **Allow write access** unchecked.
   In GitLab, use **Settings → Repository → Deploy keys → Add new key** and
   leave **Grant write permissions** unchecked. **Add SSH repository… → Open deploy-key
   settings** opens the appropriate page.
5. In the sandbox, clone through the `repository` alias. Replace
   `OWNER/PROJECT.git` with the path from your repository’s SSH URL. Include any
   parent groups in the path.

   ```sh
   git clone git@repository:OWNER/PROJECT.git
   ```

The agent can edit and commit locally; pushes are rejected by the server.
GitHub requires a different deploy key for each repository.

If you already have a repository key, use **Import and unlock** instead of
Generate. Keep the source key outside every folder mounted into the sandbox.
If the dashboard shows an alert, choose **Alerts** in the sandbox row. Choose
**Unlock existing key** when the key is locked. **Keep SSH key unlocked for**
defaults to `8h`. Enter a different duration, such as `2d`, before importing or
unlocking. The key is available immediately. Restarting the SSH service can lock
it early. Choose **Back** when you are done.
**Show public key** retrieves the public half of the unlocked key.

For an unknown SSH host, verify its fingerprint against the provider’s published
fingerprints or with your server administrator, then connect from your host
terminal to record it in `known_hosts`. Factory never accepts an unknown key
for you. See [GitHub fingerprints](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints).

## Full SSH access

Configure destinations as above, then **Import and unlock** with your existing
account key. The sandbox gets that account’s Git permissions, including access to
other repositories on the configured server and any protection bypass rights.
For other SSH servers and custom ports, see [SSH setup](ssh.md#ssh-setup).

## Restrict contributions to `ai-*` branches

Use a separate automation account with write access only to the required
repository, then connect its HTTPS token or SSH key. Configure these rules on the
server before granting the sandbox access. Factory does not verify the rules.

### GitHub

Open **Settings → Rules → Rulesets → New ruleset**. Set each ruleset to **Active**:

| Target | Rules |
| --- | --- |
| All branches, excluding `ai-*` | Restrict creations, updates and deletions. Give bypass only to the human maintainers who need to update these branches. |
| Branches matching `ai-*` | Restrict deletions and block force pushes. |
| All tags | Restrict creations, updates and deletions. Give bypass only to the human maintainers who need to publish tags. |

These rules also affect teammates and other bots. To protect only main and
release branches instead, target those branches rather than all branches.
Never give the automation account a bypass role, team or direct grant. Check
organization rules too. These controls require Pro/Team/Enterprise for private
repositories; public repositories support them on Free.

### GitLab

Under **Settings → Repository → Branch rules**, protect `*`: allow pushes and
merges only by Maintainers. Add `ai-*` with **Allowed to push and merge** set to
Developers + Maintainers, **Allowed to merge** set to Maintainers, and force push
disabled. Give the automation account the Developer role. Protect tags matching
`*` with creation restricted to Maintainers.

GitLab applies the most permissive matching rule, so inspect overlapping branch
rules. Do not add a deploy key to a protected branch’s allowed-push list.

### Check and use

Test with a disposable repository first: push `ai-test`, then confirm that pushes
to `main`, new non-`ai-*` branches, tags, force pushes and branch deletion fail.
The sandbox can change any branch covered by the permitted pattern.

With SSH-only access, ask the agent for a comparison link and PR description after pushing. Open the link in
your signed-in browser and create the request:

```text
https://github.com/OWNER/PROJECT/compare/main...ai-feature?expand=1
```

For GitLab, open **Code → Merge requests → New merge request** and select the
source and target branches. For authenticated API operations, add an HTTPS repository connection above.
Signing into `gh` inside the sandbox would expose that credential to its processes.

## CI access

A permitted push can run agent-modified code in CI, including changes to workflow
files and build scripts. For a repository dedicated to agent work, the simplest
setup is to disable Actions/CI until a maintainer reviews the change.

If CI must run, keep secret-bearing jobs behind maintainer approval and prevent
unreviewed code from reaching them. A read-only `GITHUB_TOKEN` does not protect
other secrets. On GitLab, protected `ai-*` branches can receive protected variables;
marking variables protected is insufficient here.

[GitHub deploy keys](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys) ·
[GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) ·
[GitLab branch rules](https://docs.gitlab.com/user/project/repository/branches/protection_rules/)
