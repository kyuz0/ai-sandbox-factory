"""Names and navigation shared by sandbox creation and editing."""
import json
from pathlib import Path
from typing import NamedTuple

class Category(NamedTuple):
    label: str
    section: str
    focus: str | None = None


NETWORK_LABEL = 'Network'
NETWORK_MODE_LABEL = 'Network mode'
NETWORK_COMPARISON = json.loads((Path(__file__).parent / 'browser_assets/network-modes.json').read_text())
NETWORK_MODES = tuple((mode['label'], mode['id']) for mode in NETWORK_COMPARISON['modes'])
NETWORK_HELP = {mode['id']: mode['description'] for mode in NETWORK_COMPARISON['modes']}
NETWORK_VALUES = tuple(value for _, value in NETWORK_MODES)


def network_transport(mode):
    # Existing container clients understand two transports. The gateway owns
    # the website policy. Only explicit Unrestricted mode uses a direct bridge.
    return 'unrestricted' if mode == 'unrestricted' else 'allowlist'


WEB_SEARCH_LABEL = 'Web Search'
HERMES_HOSTED_LABEL = 'Allow Nous-hosted connectors'
HERMES_HOSTED_HELP = ('Lets Hermes request account access through Nous, including Gmail. '
                      'Local MCP servers work with this off. Turning it off does not revoke previous grants.')
LOCAL_MODELS_LABEL = 'Local models'
HOSTED_PROVIDERS_LABEL = 'Built-in hosted providers'
PROVIDER_PLUGINS_LABEL = 'Provider plugins'
ADVISORS_LABEL = 'Advisors (Codex/Claude/Antigravity)'
SYSTEM_PROMPT_LABEL = 'Custom system prompt add-on'
SYSTEM_PROMPT_LIBRARY_LABEL = 'System prompt add-ons'
NO_SYSTEM_PROMPT_ADD_ON = 'No add-on'
PI_FEATURES_LABEL = 'Pi features'
VOICE_INPUT = Category('Voice input', 'voice-input-section', 'voice-enabled')
INSTALL_SYSTEM_PACKAGES = 'Install system packages…'

CONTROL_LABELS = {
    'approval': 'Approval mode',
    'inner_sandbox': 'Use inner command sandbox',
    'protect_credentials': 'Protect common credential files',
    'subagents': 'Enable optional subagents',
    'compaction_recall': 'Conversation recall',
    'browser': 'Agent browser · Betterwright',
    'protect_browser_credentials': 'Protect saved browser vault files',
    'question_forms': 'Question forms',
    'goals': 'Goals',
    'scheduling': 'Scheduled prompts',
    'native_browser': 'Enable the browser',
    'native_web_search': 'Enable web search',
    'native_approval': 'Tool approvals',
}


def network_mode_label(mode):
    return dict((value, label) for label, value in NETWORK_MODES)[mode].split(" — ")[0]


# In display order. A focus target opens the shared settings form for a saved
# sandbox. Other categories have a dedicated page for live operations.
_CATALOG = json.loads((Path(__file__).parent / 'browser_assets/settings-categories.json').read_text())
CATEGORIES = {key: Category(**_CATALOG['categories'][key]) for key in _CATALOG['pi']}
PRIMARY_CATEGORIES = {key: Category(**(_CATALOG['categories'][key] | _CATALOG['native_overrides'].get(key, {})))
                      for key in _CATALOG['native']}


def primary_categories(agent):
    from . import editor_settings
    from .primary_workspace import WEB_SEARCH_OPTIONS
    categories = {key: category for key, category in PRIMARY_CATEGORIES.items()
                  if key != 'editor-settings' or len(editor_settings.modes(agent)) > 1}
    if agent in WEB_SEARCH_OPTIONS:
        categories['network-settings'] = Category(CATEGORIES['network-settings'].label, 'network-section', agent + '-web-search')
    return categories


def categories(agent='pi'):
    if agent in ('hermes', 'opencode'):
        return {key: Category(**_CATALOG['categories'][key]) for key in _CATALOG[agent]}
    return CATEGORIES if agent == 'pi' else primary_categories(agent)

EDIT_FORMS = {action: category for action, category in CATEGORIES.items() if category.focus}
EDIT_FORMS.update({
    'model-sources': Category('Local models & provider plugins', CATEGORIES['models'].section, 'local-provider'),
})

NETWORK_PATH = f'Settings → {CATEGORIES["network-settings"].label} → {NETWORK_LABEL}'
ADVISORS_PATH = 'Settings → ' + ADVISORS_LABEL
MODEL_PROVIDERS_PATH = 'Settings → ' + CATEGORIES['models'].label
LOCAL_MODELS_PATH = MODEL_PROVIDERS_PATH + ' → ' + EDIT_FORMS['model-sources'].label
OPEN_LABELS = {'browser': 'Open in browser', 'pi': 'Open Pi CLI'}
