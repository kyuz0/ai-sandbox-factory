"""Host forms for the existing keyword and semantic document-search settings."""
import hashlib
import json

from . import embedding_models, primary_workspace
from .sandbox_options import options

FIELDS = ('knowledge_embedding', 'knowledge_embedding_provider', 'knowledge_embedding_url', 'knowledge_embedding_model')
MODES = (('Keyword search', 'off'), ('Semantic search', 'endpoint'), ('Existing offline model', 'local'))
CUSTOM = '@custom'


def describe(config):
    if primary_workspace.agent(config) != 'pi':
        return None
    selected = options(config.get('options'))
    sources = embedding_models.sources(config)
    provider = selected['knowledge_embedding_provider']
    if not provider and selected['knowledge_embedding_url']:
        matches = [name for name, row in sources.items() if row['url'] == selected['knowledge_embedding_url']]
        provider = matches[0] if len(matches) == 1 else CUSTOM
    provider = provider or next(iter(sources), CUSTOM)
    choices = [(row['label'], name) for name, row in sources.items()]
    if provider not in sources and provider != CUSTOM:
        choices.append((provider + ' (not configured)', provider))
    choices.append(('Custom server', CUSTOM))
    mode = selected['knowledge_embedding']
    revision = hashlib.sha256(json.dumps([[selected[key] for key in FIELDS], sources], sort_keys=True).encode()).hexdigest()
    return {'id': 'document-search', 'label': 'Search mode and embedding model',
        'embedding_providers': list(sources),
        'settings_revision': revision,
        'description': 'Keyword search reads matching text without an embedding service. Semantic search indexes document passages with the selected embedding model.',
        'help': 'Add document folders under Folders. Semantic indexing sends document passages and search queries to the selected embedding service; your chat model receives excerpts used in its reply. Switching search mode keeps the saved index and original files.',
        'fields': [
            {'key': FIELDS[0], 'label': 'Document search mode', 'type': 'select', 'value': mode,
             'choices': [row for row in MODES if row[1] != 'local' or mode == 'local']},
            {'key': FIELDS[1], 'label': 'Embedding service', 'type': 'select', 'value': provider,
             'choices': choices, 'visible_when': {FIELDS[0]: 'endpoint'},
             'help': 'Configured providers use their existing private connection. Custom servers must accept requests without an embedded API key.'},
            {'key': FIELDS[2], 'label': 'Embedding API base URL', 'type': 'text',
             'value': selected[FIELDS[2]] if provider == CUSTOM else '', 'network_endpoint': True,
             'visible_when': {FIELDS[0]: 'endpoint', FIELDS[1]: CUSTOM},
             'help': 'For example https://embeddings.example.com/v1. Omit /embeddings and keep credentials out of the URL.'},
            {'key': FIELDS[3], 'label': 'Embedding model ID', 'type': 'text', 'value': selected[FIELDS[3]],
             'visible_when': {FIELDS[0]: 'endpoint'},
             'help': 'Use a text embedding model advertised by this service. You can enter its exact model ID directly.'},
        ]}


def prepare(config, values):
    form = describe(config)
    if form is None:
        raise ValueError('Document-search embedding settings apply only to Pi sandboxes.')
    if not isinstance(values, dict) or values.keys() - {*FIELDS, 'settings_revision'}:
        raise ValueError('Document search accepts only its displayed mode, provider, URL and model ID. Credentials are configured separately.')
    if values.get('settings_revision') != form['settings_revision']:
        raise ValueError('The document-search settings or embedding providers changed. Keep this draft and reopen their current settings before reviewing.')
    fields = {row['key']: row for row in form['fields']}
    chosen = {key: values.get(key, fields[key]['value']) for key in FIELDS}
    if any(not isinstance(value, str) for value in chosen.values()):
        raise ValueError('Document-search choices and model IDs must be text.')
    if chosen[FIELDS[0]] not in {row[1] for row in fields[FIELDS[0]]['choices']}:
        raise ValueError('Choose Keyword search, Semantic search, or the existing offline model if it is already configured.')
    if chosen[FIELDS[0]] == 'endpoint':
        provider = chosen[FIELDS[1]]
        if provider != CUSTOM:
            source = embedding_models.sources(config).get(provider)
            if not source:
                raise ValueError('This embedding provider is no longer configured. Choose another configured provider or a custom server; your draft is kept.')
            chosen[FIELDS[2]] = source['url']
        chosen[FIELDS[2]] = chosen[FIELDS[2]].strip()
        chosen[FIELDS[3]] = chosen[FIELDS[3]].strip()
    before = options(config.get('options'))
    after = options({**before, **chosen})
    changed = [key for key in FIELDS if before[key] != after[key]]
    return {'operation': 'update', 'title': 'Document search',
        'changes': {'options': after} if changed else {},
        'summary': [{'label': fields[key]['label'], 'before': before[key], 'after': after[key],
                     'type': fields[key]['type'], 'choices': fields[key].get('choices', [])} for key in changed]}
