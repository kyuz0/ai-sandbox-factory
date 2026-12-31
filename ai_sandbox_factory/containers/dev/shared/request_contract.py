"""Versioned public settings-request contract; no host settings or credentials."""
import hashlib
import json
import unicodedata

if __package__:
    from .network_rules import parse_rules
    from .debian_packages import PACKAGE_PATTERN, package_names
    from .gpu_devices import GPU_ID_PATTERN, gpu_identifiers
else:  # The same maintained files are installed beside the isolated client/broker.
    from network_rules import parse_rules
    from debian_packages import PACKAGE_PATTERN, package_names
    from gpu_devices import GPU_ID_PATTERN, gpu_identifiers

VERSION = 1
REQUEST_VERSION = 2
# One JSON line uses the standard asyncio stream buffer budget. This is a wire
# format limit, not a limit on the sandbox's saved rules or available settings.
FRAME_BYTES = 65536
DESTINATIONS = 'add_destinations'
SEARCH = 'set_web_search_enabled'
PACKAGES = 'install_system_packages'
GPU = 'add_gpu_access'
SCRATCH_VM = 'scratch_vm'
SCRATCH_NETWORK = 'scratch_network'
SCRATCH_SIZE = 'scratch_size'
SCRATCH = frozenset((SCRATCH_VM, SCRATCH_NETWORK, SCRATCH_SIZE))
LIFECYCLE = ('create', 'start', 'stop', 'reset', 'delete')
SCRATCH_MINIMUM = {'cpus': 1, 'memory_gib': 2, 'disk_gib': 12}
MAX_PORTS = 8
# Workspace egress, primary egress and auth, inference and AWS relays.
RESERVED = frozenset((3128, 3129, 3130, 19431, 19432))


def scratch_ports(value):
    if (not isinstance(value, list) or len(value) > MAX_PORTS
            or any(type(p) is not int or not 1024 <= p <= 65535 or p in RESERVED for p in value)
            or len(value) != len(set(value))):
        raise ValueError(f'Choose up to {MAX_PORTS} different workspace application ports (1024–65535). '
                         'Factory control and proxy ports are reserved.')
    return sorted(value)


def check_scratch_size(value):
    for key, minimum in SCRATCH_MINIMUM.items():
        if type(value[key]) is not int or value[key] < minimum:
            raise ValueError(f'Scratch VM {key} must be a whole number of at least {minimum}.')


def _scratch_schema(kind, title, **fields):
    properties = {'type': {'type': 'string', 'const': kind},
                  'revision': {'type': 'string', 'pattern': '^[0-9a-f]{64}$',
                               'description': 'Use scratch.revision from status. Submit this change alone.'},
                  **fields}
    return {'title': title, 'schema': {'type': 'object', 'properties': properties,
                                      'required': list(properties), 'additionalProperties': False}}


INTENTS = {
    DESTINATIONS: {
        'title': 'Allowed destinations',
        'schema': {'type': 'object', 'properties': {
            'type': {'type': 'string', 'const': DESTINATIONS},
            'destinations': {'type': 'array', 'minItems': 1, 'items': {
                'type': 'object', 'properties': {'host': {'type': 'string'},
                                               'port': {'type': 'integer', 'minimum': 1, 'maximum': 65535}},
                'required': ['host', 'port'], 'additionalProperties': False}}},
            'required': ['type', 'destinations'], 'additionalProperties': False}},
    SEARCH: {
        'title': 'Web Search',
        'schema': {'type': 'object', 'properties': {'type': {'type': 'string', 'const': SEARCH}, 'enabled': {'type': 'boolean'}},
                   'required': ['type', 'enabled'], 'additionalProperties': False}},
    PACKAGES: {
        'title': 'Install system packages',
        'schema': {'type': 'object', 'properties': {
            'type': {'type': 'string', 'const': PACKAGES},
            'packages': {'type': 'array', 'minItems': 1,
                         'items': {'type': 'string', 'pattern': PACKAGE_PATTERN}}},
            'required': ['type', 'packages'], 'additionalProperties': False}},
    GPU: {
        'title': 'GPU access',
        'schema': {'type': 'object', 'properties': {
            'type': {'type': 'string', 'const': GPU},
            'gpus': {'type': 'array', 'minItems': 1, 'uniqueItems': True,
                     'items': {'type': 'string', 'pattern': GPU_ID_PATTERN}}},
            'required': ['type', 'gpus'], 'additionalProperties': False}},
    SCRATCH_VM: _scratch_schema(SCRATCH_VM, 'Scratch VM', action={'type': 'string', 'enum': list(LIFECYCLE)}),
    SCRATCH_NETWORK: _scratch_schema(SCRATCH_NETWORK, 'Scratch VM network',
        internet={'type': 'boolean'}, ports={'type': 'array', 'uniqueItems': True, 'maxItems': MAX_PORTS,
            'items': {'type': 'integer', 'minimum': 1024, 'maximum': 65535, 'not': {'enum': sorted(RESERVED)}}}),
    SCRATCH_SIZE: _scratch_schema(SCRATCH_SIZE, 'Scratch VM size',
        **{field: {'type': 'integer', 'minimum': minimum} for field, minimum in SCRATCH_MINIMUM.items()}),
}


def exact(value, required, optional=(), *, label='Request'):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise ValueError(f'{label} requires {", ".join(required)}'
                         + (f'; optional fields: {", ".join(optional)}' if optional else '') + '.')


def identifier(value):
    if not isinstance(value, str) or len(value) != 32 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError('Request ID must be the 32-character identifier returned by submit or status.')
    return value


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f'Duplicate JSON field {key!r}. Supply each field once.')
        result[key] = value
    return result


def loads(data):
    try:
        value = json.loads(data, object_pairs_hook=_pairs,
                           parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f'JSON number {value!r} is not supported.')))
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError(f'Cannot read settings request JSON: {error}. Supply one complete JSON object.') from None
    if not isinstance(value, dict):
        raise ValueError('Settings-request JSON must be an object.')
    return value


def frame(value):
    data = (json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
    if len(data) > FRAME_BYTES:
        raise ValueError(f'Settings request exceeds the {FRAME_BYTES}-byte JSON frame. Submit a smaller request.')
    return data


def _scratch(change):
    kind = change['type']
    exact(change, INTENTS[kind]['schema']['required'], label=INTENTS[kind]['title'])
    revision = change['revision']
    if not isinstance(revision, str) or len(revision) != 64 or any(c not in '0123456789abcdef' for c in revision):
        raise ValueError('Use the current scratch.revision from sandbox_request status.')
    if kind == SCRATCH_VM and change['action'] not in LIFECYCLE:
        raise ValueError('Choose create, start, stop, reset or delete for this scratch VM.')
    if kind == SCRATCH_SIZE:
        check_scratch_size(change)
    if kind == SCRATCH_NETWORK:
        if type(change['internet']) is not bool:
            raise ValueError('Supply true or false for internet.')
        change = {**change, 'ports': scratch_ports(change['ports'])}
    return dict(change)


def _reason(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Explain why the task needs this settings change in reason.')
    return unicodedata.normalize('NFC', text.strip())


def validate(value):
    if isinstance(value, dict) and type(value.get('version')) is int and value['version'] == REQUEST_VERSION:
        exact(value, ('version', 'changes', 'reason'))
        frame(value)
        if not isinstance(value['changes'], list) or not value['changes']:
            raise ValueError('Settings changes must contain at least one change from sandbox-request schema.')
        combined = {}
        reason = _reason(value['reason'])
        for change in value['changes']:
            if isinstance(change, dict) and isinstance(change.get('type'), str) and change['type'] in SCRATCH:
                if len(value['changes']) != 1:
                    raise ValueError('Submit a scratch VM change separately from all other changes.')
                item = _scratch(change)
            else:
                item = validate({'version': VERSION, 'intent': change, 'reason': reason})['intent']
            kind = item['type']
            previous = combined.get(kind)
            if previous is None:
                combined[kind] = item
            elif kind == SEARCH and previous != item:
                raise ValueError('Web Search cannot be both enabled and disabled in one request. Choose its final setting.')
            elif kind == DESTINATIONS:
                entries = {(row['host'], row['port']) for row in [*previous['destinations'], *item['destinations']]}
                previous['destinations'] = [{'host': host, 'port': port} for host, port in sorted(entries)]
            elif kind == PACKAGES:
                previous['packages'] = package_names([*previous['packages'], *item['packages']])
            elif kind == GPU:
                previous['gpus'] = sorted(set(previous['gpus']) | set(item['gpus']))
        result = {'version': REQUEST_VERSION, 'changes': [combined[kind] for kind in INTENTS if kind in combined], 'reason': reason}
        frame(result)
        return result
    exact(value, ('version', 'intent', 'reason'))
    if type(value['version']) is not int or value['version'] != VERSION:
        raise ValueError(f'Unsupported settings request version {value["version"]!r}. Run sandbox-request schema for the current format.')
    reason = _reason(value['reason'])
    intent = value['intent']
    if (not isinstance(intent, dict) or not isinstance(intent.get('type'), str)
            or intent['type'] not in INTENTS):
        raise ValueError('Choose an intent from sandbox-request schema: ' + ', '.join(INTENTS) + '.')
    if intent['type'] in SCRATCH:
        raise ValueError('Scratch VM requests require version 2 with exactly one change.')
    if intent['type'] == DESTINATIONS:
        exact(intent, ('type', 'destinations'), label='Allowed destinations')
        entries = intent['destinations']
        if not isinstance(entries, list) or not entries:
            raise ValueError('Allowed destinations needs at least one host and port.')
        normalized = set()
        for entry in entries:
            exact(entry, ('host', 'port'), label='Each destination')
            host, port = entry['host'], entry['port']
            if not isinstance(host, str) or any(c.isspace() or c == '#' for c in host):
                raise ValueError('Destination host must be a DNS name or IP address without whitespace, comments or a port.')
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError(f'Destination port {port!r} must be an integer from 1 to 65535.')
            if ':' in host and not host.startswith('['):
                host = f'[{host}]'
            try:
                rule, = parse_rules(f'{host}:{port}')
            except ValueError as error:
                raise ValueError(f'Cannot request destination {host!r}:{port}: {error}') from None
            normalized.add(rule)
        intent = {'type': DESTINATIONS, 'destinations': [{'host': host, 'port': port} for host, port in sorted(normalized)]}
    elif intent['type'] == GPU:
        exact(intent, ('type', 'gpus'), label='GPU access')
        identifiers = gpu_identifiers(intent['gpus'])
        if not identifiers:
            raise ValueError('Request at least one detected GPU. Use Factory Resources to remove access.')
        intent = {'type': GPU, 'gpus': identifiers}
    elif intent['type'] == PACKAGES:
        exact(intent, ('type', 'packages'), label='Install system packages')
        intent = {'type': PACKAGES, 'packages': package_names(intent['packages'])}
    else:
        exact(intent, ('type', 'enabled'), label='Web Search')
        if type(intent['enabled']) is not bool:
            raise ValueError('Web Search enabled must be true or false.')
        intent = {'type': SEARCH, 'enabled': intent['enabled']}
    result = {'version': VERSION, 'intent': intent, 'reason': reason}
    frame(result)
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()


def intents(value):
    """Return every change in an already validated request, including a saved v1 request."""
    return value['changes'] if value['version'] == REQUEST_VERSION else [value['intent']]


def schema(capabilities=None, *, request_version=REQUEST_VERSION):
    available = set(INTENTS if capabilities is None else capabilities)
    if request_version == VERSION:
        available -= SCRATCH
    intents = [row['schema'] for name, row in INTENTS.items() if name in available]
    if request_version not in (VERSION, REQUEST_VERSION):
        raise ValueError(f'Unsupported settings request schema version {request_version!r}.')
    key = 'changes' if request_version == REQUEST_VERSION else 'intent'
    choice = {'oneOf': intents} if intents else False
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'type': 'object',
            'properties': {'version': {'type': 'integer', 'const': request_version},
                           key: {'type': 'array', 'minItems': 1, 'items': choice} if key == 'changes' else choice,
                           'reason': {'type': 'string', 'minLength': 1}},
            'required': ['version', key, 'reason'], 'additionalProperties': False}


def tool_schema(capabilities=None, *, request_version=REQUEST_VERSION):
    return {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': ['schema', 'submit', 'status', 'cancel']},
        'request': schema(capabilities, request_version=request_version), 'id': {'type': 'string'}}, 'required': ['action'], 'additionalProperties': False}


def tool_call(value):
    exact(value, ('action',), ('request', 'id'), label='sandbox_request')
    action = value['action']
    if action == 'submit':
        exact(value, ('action', 'request'), label='Submit')
        return action, validate(value['request'])
    if action == 'cancel':
        exact(value, ('action', 'id'), label='Cancel')
        return action, {'id': identifier(value['id'])}
    if action == 'status':
        exact(value, ('action',), ('id',), label='Status')
        return action, {'id': identifier(value['id'])} if 'id' in value else {}
    if action == 'schema':
        exact(value, ('action',), label='Schema')
        return action, {}
    raise ValueError('sandbox_request action must be schema, submit, status or cancel.')


def visible_text(value):
    """Render untrusted reasons without terminal/HTML direction-control effects."""
    return ''.join(c if c in '\n\t' or not unicodedata.category(c).startswith('C') else f'\\u{ord(c):04x}'
                   for c in unicodedata.normalize('NFC', value))
