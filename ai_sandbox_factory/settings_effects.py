"""User-facing effects of the settings update paths, without secret values."""
from . import image_sources, web_access
from .sandbox_options import options
from .settings_catalog import CATEGORIES, NETWORK_LABEL, OPEN_LABELS, PI_FEATURES_LABEL, WEB_SEARCH_LABEL

def bullets(items):
    return '\n'.join('• ' + item for item in items)


def open_client(mode):
    return f'Choose {OPEN_LABELS[mode]} in Factory.'


def enables_pi_search(original, draft):
    if original.get('primary_agent', 'pi') != 'pi':
        return False
    before = options(original.get('options'))['web_access']
    after = options(draft.get('options'))['web_access']
    return not before['enabled'] and after['enabled']


def reconnect(mode='browser', *, opened=False, new_search_chat=False):
    action = {
        'browser': f'Refresh your browser tab, or choose {OPEN_LABELS["browser"]} if it was closed.',
        'pi': 'Restart Pi CLI.',
        None: 'Choose Open to start the coding agent again.',
    }[mode]
    if new_search_chat:
        return [web_access.NEW_CHAT] if opened else [action, web_access.NEW_CHAT]
    return ['Resume your saved conversation in the reopened client.'] if opened else [action, 'Resume your saved conversation.']


REOPEN = bullets(reconnect())
RECREATE = 'Replaces the main agent sandbox and stops its active tasks, terminals and browser processes.'
NETWORK = bullets(['Rules apply to new connections.', 'Retry any interrupted connections. No editor reload is needed.'])
MODELS = bullets(['Reopen the client to refresh model connections.', 'Select a model in the chat.'])
FOLDER = 'The new starting folder applies when you next open the client.'
APPROVALS_LABEL = CATEGORIES['approval-settings'].label


def editor_migration(config):
    from .sandbox import pendant_versions
    return ['The editor switches from Pendant to FrostPi.'] if pendant_versions(config) else []

# Keep every options key explicit so new settings require an effect assessment.
OPTION_GROUPS = {
    'opencode_searxng_url': WEB_SEARCH_LABEL,
    'hermes_read_pages': WEB_SEARCH_LABEL,
    'hermes_hosted_connectors': 'Nous-hosted connectors',
    'codex_web_search': WEB_SEARCH_LABEL,
    'claude_web_search': WEB_SEARCH_LABEL,
    'agy_web_search': WEB_SEARCH_LABEL,
    'native_approval': 'Approvals',
    'approval': APPROVALS_LABEL, 'approval_model': APPROVALS_LABEL, 'inner_sandbox': APPROVALS_LABEL,
    'protect_credentials': APPROVALS_LABEL,
    'protect_browser_credentials': 'Browser and saved vault protection',
    'browser': 'Browser and saved vault protection',
    'goals': PI_FEATURES_LABEL, 'scheduling': PI_FEATURES_LABEL,
    'question_forms': PI_FEATURES_LABEL, 'compaction_recall': PI_FEATURES_LABEL,
    'image_generation': 'Image generation', 'image_port': 'Image generation', 'image_model': 'Image generation',
    'voice_output': 'Voice output', 'voice_output_source': 'Voice output',
    'voice_output_port': 'Voice output', 'voice_output_model': 'Voice output', 'voice_output_voice': 'Voice output',
    'voice_input': 'Voice input', 'voice_input_source': 'Voice input',
    'voice_input_port': 'Voice input', 'voice_input_url': 'Voice input',
    'voice_input_model': 'Voice input', 'voice_input_language': 'Voice input',
    'knowledge_embedding': 'Document search',
    'knowledge_embedding_url': 'Document search',
    'knowledge_embedding_provider': 'Document search',
    'knowledge_embedding_model': 'Document search',
    'disabled_skills': 'Skills', 'web_access': WEB_SEARCH_LABEL, 'website_groups': NETWORK_LABEL,
    'communications': 'Slack tools', 'git_identity': 'Git commit identity',
}


def configuration_changes(original, draft):
    """Describe changes to sandbox settings without credential values."""
    before, after = options(original.get('options')), options(draft.get('options'))
    native = original.get('primary_agent', 'pi') not in ('pi', 'hermes', 'opencode')
    groups = {'Browser' if native and key == 'browser' else title
              for key, title in OPTION_GROUPS.items() if before[key] != after[key]}
    if image_sources.mode(original) != image_sources.mode(draft):
        groups.add(image_sources.LABEL)
    for key, title in {'network': NETWORK_LABEL, 'memory': 'Memory limit', 'gpus': 'GPU access', 'scratch_vm': 'Scratch VM',
                       'subagents': PI_FEATURES_LABEL,
                       'local_model_ports': 'Local model access', 'env_file': 'Environment file'}.items():
        if (original.get(key) or None) != (draft.get(key) or None):
            groups.add(title)
    from .sandbox import parse_rules
    if draft.get('network', 'allowlist') != 'unrestricted':
        previous = original.get('allowlist', '') if original.get('network', 'allowlist') != 'unrestricted' else ''
        if set(parse_rules(previous)) != set(parse_rules(draft.get('allowlist', ''))):
            groups.add(NETWORK_LABEL)
    if draft.get('_curlie_list'):
        groups.add('Curlie website list')
    providers = original.get('model_providers', {'local': {}})
    if isinstance(providers, list):
        providers = {row['name']: row.get('settings', {}) for row in providers}
    if not native and providers != draft.get('model_providers', {'local': {}}):
        groups.add('Model provider plugins')
    if draft.get('library_skills') or draft.get('remove_skills') or draft.get('skill_repo'):
        groups.add('Skills')
    if draft.get('_provider_keys'):
        groups.add('Provider credentials')
    if draft.get('_communication_keys'):
        groups.add('Slack credentials')
    if draft.get('_search_keys_changed'):
        groups.add('Search credentials')
    return sorted(groups)


def configuration_notes(original, draft, mode='browser'):
    groups = set(configuration_changes(original, draft))
    migration = editor_migration(original) if mode is not None else []
    notes = [RECREATE, *migration, 'Workspace files and saved chats are kept.',
             *reconnect(mode, new_search_chat=enables_pi_search(original, draft))]
    if groups & {'Skills', PI_FEATURES_LABEL, APPROVALS_LABEL}:
        notes.append('Earlier chat messages stay unchanged; a new chat gives a clean context.')
    before, after = options(original.get('options')), options(draft.get('options'))
    if ('Browser and saved vault protection' in groups or 'Browser' in groups) and after['browser']:
        if mode is None:
            notes.append('Open a new browser viewer link from the coding agent.')
        else:
            notes.append('Reopen the browser viewer; websites may require login.')
    if 'Git commit identity' in groups:
        notes.append('Identity applies to future commits; repository-local Git settings take precedence.')
    previous = original.get('model_providers', {'local': {}})
    if isinstance(previous, list):
        previous = {row['name']: row.get('settings', {}) for row in previous}
    if mode is not None:
        removed = set(previous) - set(draft.get('model_providers', {'local': {}}))
        local_disabled = original.get('local_model_ports') and not draft.get('local_model_ports')
        if removed or local_disabled:
            notes.append('Select another model in chats using a removed connection.')
    return notes
