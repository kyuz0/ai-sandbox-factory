# Web search and website access

## Network access

**Restricted** is the default. Sandbox HTTP and HTTPS traffic goes through
a gateway that checks allowed hostnames and ports. Shell approvals leave these
rules in effect. **Unrestricted** gives the container ordinary network access.
[How isolation works](architecture.md#restricted-networking)

Open **Network and Web Search → Network** during creation or under **Settings**
for an existing sandbox. Pick **Website categories** such as **Python** for PyPI,
**npm** for JavaScript packages, **GitHub** for repositories and release downloads,
or **Hugging Face** for models and datasets. For private registries, redirects or
binaries hosted elsewhere, add the exact hostname or IP address and port under
**Additional allowed destinations**, one per line, for example
`packages.example.com:443`, `10.89.0.1:4280` or `[2001:db8::5]:4280`. An IP
rule allows requests to that address on that port. A hostname that resolves
to the same address needs its own rule. Loopback and unspecified addresses
point back to the gateway and cannot be used to reach the host.

For a web service on the host computer, try `host.docker.internal` with the
service’s port. For example, in **Restricted** mode, allow
`host.docker.internal:4280` and open `http://host.docker.internal:4280` from
the sandbox. Use the service’s actual protocol and port. The sandbox has its
own `localhost`. If the request fails, check whether the container engine
provides the host name and whether the service listens on a reachable address.

Use `curl` against the service’s HTTP or HTTPS URL to test access. **Restricted**
mode blocks external `ping` and direct DNS queries. Configure Git over SSH
through **Connectors → SSH & Git**. [Managed SSH](ssh.md)

Choose **Apply** to save. Changing only hosts or categories restarts the gateway
and may disconnect active requests. The sandbox and its terminals keep running.
Changing **Network mode** prompts you to recreate the sandbox. In Pi and FrostPi,
changing **Web Search** also prompts recreation.

## Native coding agents

For Codex, Claude Code and Antigravity, **Network and Web Search → Enable web search**
controls the agent’s built-in search. It is off in new sandboxes. Changing this
setting preserves the sandbox, active terminals and saved chats. Reopen the agent’s
CLI or reload the VS Code window to apply the choice.

Turning search off in Claude Code and Antigravity leaves ordinary web fetching
available under the current network rules.

![Native coding-agent network and web-search settings](native-web-search.png)

## Web search

Enable **Web Search** under **Network and Web Search** to add `web_search` and
`fetch_content` in Pi and FrostPi. After enabling Web Search for an existing sandbox,
start a new Pi or FrostPi chat to use the new tools. Saved conversations keep their
previous tools and remain available. [Search extension](https://github.com/nicobailon/pi-web-access)

### Use SearXNG

Use a [SearXNG server that accepts JSON searches](https://docs.searxng.org/dev/search_api.html).
You need its address, for example `https://search.example.org`. No API key is needed.
The server receives your query and may pass it to several search engines.

For **Pi, FrostPi or Hermes**, open **Network and Web Search** in Settings
or in the Expert setup.

1. Enable **Web Search**. Choose **Add provider → SearXNG** and enter the server URL.
2. Select **Only SearXNG** under **Search mode**.
3. For a backup, choose another configured provider under **If search fails**.
   For example, choose Exa, then Brave Search. Each backup can receive the same query.
   Leave **No fallback** selected to keep searches on SearXNG.
4. Review the changes and apply them.

For **OpenCode**, enter the **SearXNG server URL** in the same section.
This sets the default for its built-in web search tool. Clear the URL to use
OpenCode’s usual provider picker. OpenCode uses one provider at a time.

Use a server name the sandbox can reach. For a service on the Factory host
with the local gateway configured, use `http://local-model.internal:PORT`.
If the server returns HTTP 403, check its JSON settings and access rules.

### Choose a search order

With an explicit order, each query starts with your first ready provider.
A temporary service failure or rate limit can send the query to the next
provider. A valid empty SearXNG response or HTTP 403 ends that search.
Pi can also stop at its overall timeout before reaching a backup.

**Automatic fallback** keeps Pi’s built-in selection among the configured
providers. A new Pi setup starts with keyless Exa. Pi also supports OpenAI,
Brave Search and Tavily. Exa accepts an optional API key in its Edit dialog.

Each row shows whether its key or server URL is configured. Providers missing
required settings are inactive. In an **Only…** mode, other providers stay saved
for later use. **Edit** lets you replace or explicitly remove a key; leaving the
key field empty keeps it. Changing a custom endpoint requires its own key.
If no selected provider is ready, search is unavailable until one is configured;
chat and direct page fetching remain available.

Factory allows the active search providers’ endpoints automatically, including
`mcp.exa.ai` for keyless Exa and `api.exa.ai` for keyed Exa. To read a result directly
in **Restricted** mode, allow the website through a category or an exact hostname
and port.

For example, enable Exa and the **Python** category, then ask:

> Find Python’s documentation on list comprehensions and read the relevant page.

Search requests go to Exa. Reading `docs.python.org` goes directly to that host
through the sandbox gateway. Exa can also include text from other sites in its
search response. Hosted page-reader fallbacks are off.

Pi can search and read the text the search provider returned without asking for
approval. Searching does not open the pages in the background. When Pi needs to
open a result, it uses `fetch_content`. Your approval mode still applies to that
request, even in **Unrestricted** mode.

## Website categories

Each group has an **Allow all** checkbox that selects every category listed in
that group. Clear it to deselect them together, or use the individual checkboxes.
Factory saves the selected categories by name.

Under **Developer services**, select **VS Code extensions** to allow extension
catalogue requests and downloads from Open VSX for the browser editor. An
extension that downloads additional tools or data may need another allowed
destination. [code-server FAQ](https://coder.com/docs/code-server/FAQ)

The Docker Hub category uses the [Docker allowlist](https://docs.docker.com/desktop/enterprise/allow-list/)
for authentication, registry access and image downloads over HTTPS.
The other developer categories come from
[V2Fly domain-list-community](https://github.com/v2fly/domain-list-community):
Python, npm, Rust, GitHub, Hugging Face, Stack Exchange and Read the Docs.

Under **Hermes**, select **Hermes Marketplace** to install skills and plugins
from GitHub. Factory allows `hermes-agent.nousresearch.com`, `nousresearch.github.io`,
`github.com`, `api.github.com` and `raw.githubusercontent.com`. This also allows
other repositories on those hosts. Select **ClawHub** separately for skills
hosted on `clawhub.ai`. Both are off by default. These choices grant network
access only. A plugin may need other services or packages when you use it.

Under **Authentication**, select **Microsoft Entra / Microsoft 365** for Microsoft
public-cloud sign-in, MFA, password reset and authentication CDN hosts. This
includes `login.microsoftonline.com`, `login.live.com` and the `aadcdn` hosts under
Microsoft's authentication CDN domains. The bundled list follows
[Microsoft's sign-in guidance](https://learn.microsoft.com/en-us/azure/azure-portal/azure-portal-safelist-urls?tabs=public-cloud)
and the authentication entries in its
[Microsoft 365 endpoint list](https://learn.microsoft.com/en-us/microsoft-365/enterprise/urls-and-ip-address-ranges?view=o365-worldwide).
It is updated with Factory releases. Add your application's host and any
company-specific federation/ADFS host as individual allowed destinations.

Factory installs these optional **Authentication** lists on your computer.

- **Google sign-in** allows Google Account sign-in and Sign in with Google. [Google Identity Services](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid)
- **Gmail** adds webmail and attachment hosts and includes the Google sign-in
  hosts. Remote images, add-ons and other Workspace services can require
  additional destinations. [Gmail firewall settings](https://knowledge.workspace.google.com/admin/gmail/advanced/gmail-firewall-settings) · [Gmail attachment help](https://support.google.com/mail/answer/6584)
- **GitHub sign-in** allows the browser login and consent pages on `github.com`
  and their assets. [GitHub login documentation](https://docs.github.com/en/apps/creating-github-apps/writing-code-for-a-github-app/building-a-login-with-github-button-with-a-github-app)
- **Facebook and Meta sign-in** allows Facebook Login and the Meta account
  sign-in site. [Facebook Login endpoints](https://developers.facebook.com/docs/graph-api/guides/versioning) · [Meta account help](https://www.meta.com/help/connected-experiences/1613279052885559/)

Add the destination app and any organization-specific login hosts separately.
The GitHub and Facebook sign-in grants also allow other pages on `github.com`
and `www.facebook.com`, which share the login hostnames.

Under **Topics**, **News and press** combines UT1 Toulouse and Curlie. Financial
information, banking and library resources come from UT1 Toulouse through its
public mirror. [UT1 Toulouse](https://dsi.ut-capitole.fr/blacklists/) ·
[Public mirror](https://github.com/olbat/ut1-blacklists)

Curlie also supplies Health, Science and environment, Government and law,
Business and economics, Technology, Education and reference, History and
society, Arts and culture, Sports and leisure, and Consumer information.
These categories use English-language directory branches, including regional
listings for health, education, government and law. Select the topics you need
and add any missing host under **Additional allowed destinations**.

With content from [Curlie.org](https://curlie.org/) - the largest human-edited
directory of the web. Contribute by submitting a website or becoming an editor.
[Curlie license](https://curlie.org/docs/en/license.html)

Factory checks for V2Fly and UT1 updates when you start a sandbox or apply
network rules, at most once a day. If a source is unavailable, Factory uses the
last copy it has. Factory includes the Curlie hostname lists for all 11 supported
topics, so creating a sandbox needs no Curlie download. If you have already
downloaded a list, Factory uses your saved copy.

In the terminal UI, **Website categories → Topics → Curlie website list** shows
the download date. Choose **Check for newer list** to see if an update is available, then
choose whether to download it (about 180 MB). If the update fails, the current
list stays available. A successful update changes the list for future sandboxes.
Each existing sandbox keeps its current list. To update one, open its Network
settings, select **Use newer list**, and choose **Apply**. Opening a website
never downloads a list.

Categories grant HTTP and HTTPS access, including the listed domains’ subdomains
unless the source specifies an exact hostname. Category grants exclude private
and loopback addresses; explicit host-and-port rules support local model
servers and internal services.

Some groups include user-published content, and UT1’s coverage varies between
topics. Allowed hosts can receive uploads as well as serve downloads. HTTPS rules restrict the
connection’s hostname and port, not individual pages or what the site returns.

## Reuse your configuration

**Save as default Web Search** saves providers, search mode and API keys for new
sandboxes.

**Copy from sandbox…** loads another sandbox's web settings into the form.
Select **Include Web Search API keys** to copy keys from a running source.
A source without saved Web Search keys has no key-copy checkbox.
A stopped sandbox can supply its settings; start it first if you want its keys.
In an existing target sandbox, leaving this unchecked keeps that target's keys
for matching providers and endpoints. In a new sandbox, it copies no keys.

Reusable keys are stored separately in
`~/.config/ai-sandbox-factory/web-access-keys.json` with owner-only permissions
(or under `XDG_CONFIG_HOME`). Each new sandbox receives its own copy. Keys are
matched to the provider and endpoint and are never included in `cockpit.json`,
profile packages or exported options. Removing a key and saving defaults again
removes it from the reusable configuration.

## Pi and FrostPi settings

Both use the sandbox’s `~/.pi/agent/web-search.json`. The manager sets the chosen
providers, search mode, restricted-network proxy and direct page fetching. It preserves manual
advanced settings across ordinary restarts, but changing managed search settings
replaces the generated configuration. Reload an open Pi/FrostPi session after
changing it. See the extension’s [configuration reference](https://github.com/nicobailon/pi-web-access#configuration)
for additional providers. Add their endpoints in **Settings → Network and Web Search → Network**.

Each sandbox keeps its API keys in its private home. Saving reusable defaults
also stores a private copy on the workstation; keys never appear in command arguments. The coding agent runs as the same user and can read them.
For CLI use, enter a configured provider’s key at a masked prompt:

```sh
ai-sandbox-factory web-key my-project --provider brave
```

Use `--key-stdin` to pipe a key from a secret manager.

Sending an empty value removes that service’s saved key. Environment variables
supported by pi-web-access may override file settings for an allowed provider.
OpenAI supports an optional Responses endpoint URL and search model; SearXNG
requires its server URL. The OpenAI search model is selected independently of
Pi’s coding model.

For interactive navigation, enable [Browser · Betterwright](usage.md#see-and-interact-with-the-agents-browser).

## CLI configuration

Pass an options file during creation or as `options` in an `update` settings file:

```json
{
  "web_access": {"enabled": true, "mode": "auto", "providers": {"exa": {}, "brave": {}}},
  "website_groups": ["dev-python", "dev-npmjs"]
}
```

Save Brave’s key with the command above to activate it.

For SearXNG first and Exa as a backup in Pi or Hermes, use the following options.
The order comes from `mode`. Set it to `"searxng"` to use only SearXNG.

```json
{
  "web_access": {
    "enabled": true,
    "mode": "searxng,exa",
    "providers": {"searxng": {"endpoint": "https://search.example.org"}, "exa": {}}
  }
}
```

For OpenCode, use `{"opencode_searxng_url": "https://search.example.org"}`.

For an existing sandbox, keep your manual rules in a file and pass category IDs
such as `dev-python` and `ut1-press`. [Category IDs](../ai_sandbox_factory/network-catalog/groups.json)

```sh
ai-sandbox-factory network my-project --allowlist hosts.txt \
  --website-groups dev-python ut1-press
```

An empty `--website-groups` removes all category grants. Omitting the flag preserves
the selection.
