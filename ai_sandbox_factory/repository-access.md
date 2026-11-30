## Choose access

**Read only** allows clone, fetch and reading requests, issues and CI. Local edits and commits work. This connection rejects pushes and API changes.

**Contribute** adds Git pushes and creating or updating pull/merge requests. **Create and update issues** also allows issue changes. The Git host decides which branches, tags and merge operations the token's account can use.

The branch prefix (normally `ai-`) names agent branches in both modes; it does not enforce permissions.

## Recommended setup

Give the agent a separate identity or project token. Protect main and release branches on the Git host, keep merging with reviewers, and allow the agent to push its topic branches. Protect tags too if it must not create releases. Check overlapping branch rules and bypass roles: a permissive rule or account can defeat the intended restriction.

**GitHub:** create a fine-grained personal access token for only the selected repository.

- **Read only:** grant read access to Contents, Pull requests, Issues, Actions and Commit statuses as needed.
- **Contribute:** use Contents and Pull requests read/write; keep Actions and Commit statuses read-only. Add Issues read/write only when needed.

Configure branch rules separately. GitHub's Contents write permission can also authorize merging when branch rules allow it. A fine-grained token requires ownership or organization membership; outside/repository collaborators need a classic token with the broader `repo` scope. The token inherits its owner’s branch-rule bypass rights. Fine-grained personal tokens use Actions and commit statuses for CI; GitHub’s Checks API requires a different supported token type.

**GitLab:** create a project access token for a dedicated bot.

- **Read only:** Reporter with `read_repository` and `read_api`.
- **Contribute:** Developer with `api` for repository and API operations.

Protect main/release branches against Developer pushes and merges, and protect release tags. Ordinary topic branches can stay unprotected, so they do not receive protected CI variables. On versions offering fine-grained tokens, choose the matching repository and API operations instead of broad `api` access. The [repository guide](https://github.com/kyuz0/ai-sandbox-factory/blob/main/docs/repository-access.md) explains stricter `ai-*`-only rules and host setup.

Set an expiry and revoke or rotate the token on the Git host when access should end. Review CI permissions and secrets there: an agent that can change pipeline code may be able to run that code with CI's credentials.

## Save the token

Save the repository connection first. Open **Token…** in Factory, or run the shown `repository-login` command on your computer. Never paste a token into agent chat, a clone URL or a profile.

Factory keeps each sandbox's tokens in its private repository companion volume. Tokens are not copied or exported. Removing a connection stops new requests; an accepted transfer can finish. Its token stays saved until you use **Saved tokens… → Forget token…** or delete the sandbox. Re-adding the same connection can reuse that token. A saved token may still be expired or lack permission.

## SSH keys

**Add SSH repository…** configures an SSH destination. A read-only deploy key can provide clone/fetch access; an account key can have broader access. SSH permissions come from the key's account and the Git server. They are separate from the HTTPS connection's Read only setting.
