# Share a sandbox setup

**Export settings** saves a sandbox’s settings and container profile
in one `name-settings.zip` file. Send that file to someone else, or keep it to
create another sandbox later. The source sandbox and its Library are not needed
when importing.

## Export and import

1. Open the sandbox’s **Actions… → Export settings…**, choose a filename and export.
   In the browser editor, open **Settings** and choose **Export settings** to download the file.
2. On the destination computer, choose **Import settings…** on Factory’s home screen.
3. Choose a sandbox name and workspace, then review the settings. Select local
   folders and connect accounts where needed. You can remove unwanted connections.
4. Choose **Create and start sandbox**.

The usual creation review lets you change the imported choices. Import does not
register packages in Library or change another sandbox.

| Included | Set up on the destination |
| --- | --- |
| Applied container profile (including services), skills and provider definitions | Workspace, additional folders, environment file and Pi configuration folder |
| Network rules, approvals and other saved choices | Sign-ins, service tokens and model credentials |
| Nonsecret connection details and selected connector operations | Git author and browser connection |
| Factory-managed agent instructions | The agent’s selected conversation/default model |

Project files, saved chats, private home and database contents are not copied.
Each new sandbox starts with its own private state and generated service credentials.
Manually installed container packages are included only if recorded in the profile’s
Dockerfiles. Imports build with the destination’s Factory runtime; the archive contains
build definitions, not container images.

Export uses the profile currently applied to the sandbox. Unapplied edits in an editable folder
are left out, and Factory tells you when they differ. Profile files are included
as authored; inspect any secrets you placed in those files before sharing them.
Import settings only from a source you trust: its Dockerfiles and scripts execute
during builds and setup.

## Command line

```sh
ai-sandbox-factory export-settings dev --output dev-settings.zip
ai-sandbox-factory inspect-settings dev-settings.zip
ai-sandbox-factory create next --from-settings dev-settings.zip --workspace "$PWD" --start
```

Use `inspect-settings FILE --json` for the settings and required local choices.
For repeatable imports, pass `--settings-digest SHA256` with the digest shown by
inspection. A changed file is rejected before creation.

Pass `--config local.json` for local choices or changes. For example:

```json
{
  "extra_folders": [{"name": "reports", "source": "/data/reports", "read_only": true}],
  "options": {"browser": false}
}
```

`options` and `editor` merge with imported values. The Web Search `providers` map
replaces the selected providers. Other fields replace the imported choice:
`extra_folders: []`, for example, removes all additional folders.
Setting `local_model_ports` selects the local model provider. Clearing the ports removes it.
Supply `model_providers` alongside the ports to choose the providers explicitly.
An AWS `profile` alone selects the local account while preserving the imported
role, region and grants. Supply credentials through the existing
[creation credential input](cli.md#creation-files-and-credentials).

Git repository connections keep their project URLs and access choices. Set up
the recipient sandbox’s tokens separately in **SSH & Git**; tokens are never
exported. [Repository setup](repository-access.md)

For an included HTTPS connector, save its token with
`connector-login ID --from-settings FILE` before creating the sandbox. To replace its token later, open the service in **Settings → Connectors** and choose **Set up token…**, or run
`connector-login ID --sandbox NAME`. Sandboxes using the same connector ID, operation names and service URLs share the token. Each connector uses the replacement at its next start.

## Customize or share a container profile

Use **Settings → Container profile → Create editable copy…** to create an editable
profile folder outside the project. The [profile authoring guide](profiles.md#write-a-profile)
describes its Dockerfiles, services and instructions. Commit that folder to Git
when you want to version or share just the container profile.

**Create from existing…** can share an editable profile folder on the same computer.
Each sandbox keeps its own settings and data. Review and apply profile changes in
each sandbox you want to update. Export/import instead includes the installed
profile as an independent copy.
