# Hosted models

During creation or in **Settings → Model Providers**, look under
**Built-in hosted providers** and choose **Connect hosted provider…**.
Save your connection. When you create a sandbox, wait for it to start, then
choose a model, select **Use as default**, and select **Continue** to open your
editor. In an existing sandbox you can choose the default model in
**Model Providers** after saving the connection.

| Provider | What to enter | Model selection |
| --- | --- | --- |
| OpenRouter | API key | Refresh loads Pi’s catalogue and applies OpenRouter’s account model list. |
| Together | API key | Choose a catalogue model available to your account. |
| Hugging Face | Hugging Face token with Inference Providers permission | Choose a model served by Hugging Face Inference Providers. Requests use Hugging Face routing and billing. |
| Azure / Foundry | API key and inference endpoint | Select the underlying model, then enter your Azure deployment name. Both native Azure Responses and Foundry Chat Completions models are supported. |
| AWS Bedrock | Region and bearer token, or AWS access key and secret; session token for temporary credentials | Select the exact model/profile ID from the catalogue. For an account-specific inference profile, select its underlying model and enter the profile ID or ARN. |

Pi’s catalogue supplies context limits, output limits, image support and reasoning
settings. Bedrock profile ARNs must use the configured AWS
region. For models absent from the catalogue, use Pi’s `models.json`; see [custom providers](providers.md#hosted-services).

Use **Test selected model** to check the connection with a short prompt.

To see whether your OpenRouter key works, ask Pi “Can you check my OpenRouter
connection?” This sends a connection check without running a model. It’s also
available for managed provider plugins that supply their own connection test.
If you’ve just added your first provider that supports this check, reload Pi or
FrostPi before asking. [How approval works](approvals.md#check-a-saved-provider-key)

## Credential isolation

Factory stores these credentials in a separate inference container. Pi, FrostPi
and browser-editor extensions receive a local API endpoint and a placeholder token.
The companion adds the real key, or signs AWS requests, before sending them to the
configured service.

Factory adds `pi.dev` to the sandbox’s network rules for model metadata. Provider
API requests go through the companion, so you do not need to add their hosts to the
sandbox allowlist. See [architecture](architecture.md#inference-credentials) for the
route and authentication controls.

Code inside the sandbox can use the configured models and consume account quota.
Use provider-side budgets and account permissions to limit that access. Keys entered
manually in FrostPi, Pi or workspace files remain readable inside the sandbox; use
Factory's connection form for isolated credentials.

Replacing a key keeps both containers running. Changing endpoints or routes restarts
the inference companion. Reopen Pi/FrostPi after changing models or endpoints; an
existing chat retains its selected model.

Use **Connection…** to replace a key or expired AWS session. Leave credential fields
empty to retain saved values; supply all temporary AWS credential fields together.
Changing an Azure origin or AWS region requires credentials again. **Remove** deletes the saved
connection credentials from the companion while retaining model definitions.

Installed provider plugins, including company-specific discovery, remain under
**Settings → Model Providers → Local models & provider plugins…**. Their setup contract is documented
in [Providers](providers.md).
