"""Shared editor preferences; plaintext passwords stay in the private handoff."""
import hashlib
import hmac
import json

from . import editor_settings, primary_workspace, settings_catalog

MOBILE = {'hermes_mobile', 'hermes_mobile_port'}


def mobile_fields(value):
    return [{'key': 'hermes_mobile', 'label': 'Enable Hermes Mobile', 'type': 'checkbox',
             'value': value.get('hermes_mobile', False), 'help': editor_settings.MOBILE_HELP},
            {'key': 'hermes_mobile_port', 'label': 'Localhost port', 'type': 'text', 'depends': 'hermes_mobile',
             'value': value.get('hermes_mobile_port', editor_settings.DEFAULTS['hermes_mobile_port']),
             'help': 'Choose a different port for each sandbox, from 1024 to 65535.'}]


PUBLIC = MOBILE | frozenset(('mode', 'allow_uploads', 'address', 'port', 'password_action', 'certificate', 'private_key'))


def revision(state, *, value=None):
    return hashlib.sha256(json.dumps(editor_settings.load(state) if value is None else value, sort_keys=True).encode()).hexdigest()


def private(value=None):
    if value is None:
        return {}
    if not isinstance(value, dict) or value.keys() - {'password'} or any(not isinstance(item, str) for item in value.values()):
        raise ValueError('Editor credentials accept only the new password. Enter it in the password field; it is never saved in a draft.')
    password = value.get('password', '')
    if any(character in password for character in '\r\n\0'):
        raise ValueError('The editor password must be a single line without null characters. Reenter it; the other settings are kept.')
    try:
        password.encode('utf-8')
    except UnicodeError:
        raise ValueError('The editor password contains invalid Unicode. Reenter it; its contents were not saved.') from None
    return {'password': password} if password else {}


def describe(config, state):
    previous = editor_settings.load(state)
    fields = [
        {'key':'mode', 'label':'Client', 'type':'select', 'value':previous['mode'],
         'choices':[(label,key) for key,label in editor_settings.modes(primary_workspace.agent(config)).items()]},
        {'key':'allow_uploads', 'label':'Allow file uploads', 'type':'checkbox', 'value':previous['allow_uploads'], 'visible_when':{'mode':'browser'}},
        {'key':'address', 'label':'Listen address', 'type':'text', 'value':previous['address'],
         'help':'Leave empty for this computer only. A custom address requires a password; a non-local address also requires HTTPS.'},
        {'key':'port', 'label':'Editor port', 'type':'text', 'value':str(previous['port']) if previous['port'] else '',
         'help':'Leave empty to choose automatically, or enter a port from 1 to 65535.'},
        {'key':'password_action', 'label':'Editor password', 'type':'select', 'value':'keep',
         'choices':[('Keep saved password' if previous['password_hash'] else 'Keep password off','keep'),
                    ('Set a new password','set'), *([('Remove saved password','clear')] if previous['password_hash'] else [])]},
        {'key':'password', 'label':'New editor password', 'type':'password', 'value':'', 'secret':True,
         'visible_when':{'mode':'browser', 'password_action':'set'}, 'help':'Use at least 12 characters. The password stays in this form until you apply; it is not saved with your draft.'},
        {'key':'certificate', 'label':'HTTPS certificate file on this computer', 'type':'text', 'value':previous['certificate'], 'browse':{'mode':'file'}},
        {'key':'private_key', 'label':'HTTPS private key file on this computer', 'type':'text', 'value':previous['private_key'], 'browse':{'mode':'file'},
         'help':'Provide both files for HTTPS. Use an unencrypted key and a certificate trusted by the connecting browser.'},
    ]
    if primary_workspace.agent(config) in ('hermes', 'opencode'):
        mobile = primary_workspace.agent(config) == 'hermes' and config.get('engine') == 'podman'
        extra = [dict(field, group='hermes-mobile') for field in mobile_fields(previous)] if mobile else []
        groups = [{'id': 'hermes-mobile', 'label': 'Hermes Mobile', 'collapsed': True,
                   'state_field': 'hermes_mobile'}] if mobile else []
        return {'id': 'editor', 'label': settings_catalog.CATEGORIES['editor-settings'].label,
                'description': f"Open {editor_settings.modes(primary_workspace.agent(config))['browser']} on this computer or use the terminal.",
                'settings_revision': revision(state, value=previous), 'fields': fields[:1] + extra, 'groups': groups}
    for field in fields[2:]:
        field['group'] = 'browser-connection'
        field.setdefault('visible_when', {'mode':'browser'})
    return {'id':'editor', 'label':settings_catalog.CATEGORIES['editor-settings'].label,
            'description':'Choose how to open this sandbox. Browser connection settings stay on the computer running Factory.',
            'settings_revision':revision(state, value=previous), 'fields':fields,
            'groups':[{'id':'browser-connection','label':'Browser connection','collapsed':True}]}


def candidate(state, stage, credentials=None, *, hash_password=False):
    if not isinstance(stage, dict) or stage.keys() != {'values','expected'}:
        raise ValueError('The editor stage needs its reviewed choices and saved revision. Review Editor settings again.')
    values = stage['values']
    if not isinstance(values, dict) or values.keys() != PUBLIC:
        raise ValueError('The editor review contains unsupported or private settings. Review its displayed fields again.')
    previous = editor_settings.load(state)
    if revision(state, value=previous) != stage['expected']:
        raise ValueError('Editor settings changed after review. Review their current values before applying; no settings were changed.')
    action = values['password_action']
    if action not in ('keep','set','clear'):
        raise ValueError('Choose Keep, Set a new password, or Remove saved password for the editor.')
    secret = private(credentials)
    if action == 'set':
        if not secret:
            raise ValueError('Enter a new editor password before reviewing. The nonsecret draft is kept; passwords are not recovered from saved drafts.')
        editor_settings.validate_password(secret['password'])
        digest = editor_settings.password_hash(secret['password']) if hash_password else previous['password_hash']
    else:
        if secret:
            raise ValueError('The editor review is not setting a password. Keep its private input in the form and review the selected password action again.')
        digest = previous['password_hash'] if action == 'keep' else ''
    value = editor_settings.validate({**previous, **{key:item for key,item in values.items() if key != 'password_action'}, 'password_hash':digest},
                                     password_pending=action == 'set' and not hash_password)
    editor_settings.tls_context(value)
    return value


def prepare(config, state, values, credentials=None):
    if not isinstance(values, dict) or values.keys() - (PUBLIC | {'settings_revision','password'}):
        raise ValueError('Editor settings accept only the displayed client and browser connection fields.')
    descriptor = describe(config, state)
    before = {field['key']:field['value'] for field in descriptor['fields'] if field['key'] in PUBLIC}
    allowed_mobile = MOBILE.intersection(before)
    if MOBILE.intersection(values) - allowed_mobile:
        raise ValueError('Hermes Mobile requires a Hermes sandbox with rootless Podman.')
    if primary_workspace.agent(config) in ('hermes', 'opencode'):
        before = {**{key: value for key, value in editor_settings.load(state).items() if key in PUBLIC},
                  'password_action': 'keep'}
        if any(key in PUBLIC and key not in allowed_mobile | {'mode'} and value != before.get(key) for key, value in values.items()):
            raise ValueError('This web app uses a private connection on this computer.')
    before = {**{key: editor_settings.DEFAULTS[key] for key in MOBILE}, **before}
    selected = {**before, **{key:value for key,value in values.items() if key in PUBLIC}}
    if not selected['hermes_mobile']:
        selected['hermes_mobile_port'] = before['hermes_mobile_port']
    if selected['mode'] not in editor_settings.modes(primary_workspace.agent(config)):
        raise ValueError('Choose a client supported by this sandbox’s coding agent.')
    if selected['mode'] != 'browser':
        selected = {**before, 'mode':selected['mode'], **{key: selected[key] for key in allowed_mobile}}
    try:
        if isinstance(selected['port'], bool):
            raise ValueError('Boolean ports are not supported')
        selected['port'] = int(selected['port'] or 0)
    except (TypeError,ValueError):
        raise ValueError(f'Editor port {selected["port"]!r} must be empty or a number from 1 to 65535.') from None
    expected = values.get('settings_revision', descriptor['settings_revision'])
    stage = {'values':selected, 'expected':expected}
    secret = private(credentials if credentials is not None else {'password':values.get('password','') if selected['mode'] == 'browser' else ''})
    target = candidate(state, stage, secret)
    previous = editor_settings.load(state)
    changed = target != previous or selected['password_action'] == 'set'
    rows = []
    for field in descriptor['fields']:
        key = field['key']
        if key not in PUBLIC:
            continue
        if key == 'password_action':
            if selected[key] == 'set' or selected[key] == 'clear' and previous['password_hash']:
                rows.append({'label':'Editor password','type':'text','before':'Set' if previous['password_hash'] else 'Off',
                             'after':'Set a new password' if selected[key] == 'set' else 'Off'})
        elif target[key] != previous[key]:
            rows.append({'label':field['label'],'type':field['type'],'before':previous[key],'after':target[key], 'choices':field.get('choices',[])})
    return {'operation':'save-editor','title':descriptor['label'],'editor':stage if changed else None,
            'editor_private':secret if changed else {}, 'summary':rows,
            'completion':'Editor settings saved. Open the sandbox to use the selected client.'}


def verify_private(state, plan, credentials, manager_job):
    """Bind the private worker input to the exact admitted public review."""
    from . import manager_connections
    from .manager_store import Store
    if not isinstance(credentials, dict) or credentials.keys() - {'password','verifier'}:
        raise ValueError('The editor worker received unsupported private fields. No changes were started.')
    secret = private({key:value for key,value in credentials.items() if key == 'password'})
    if manager_job:
        store = Store(state.parent)
        job = store.get('jobs', manager_job)
        saved = store.get('reviews', job['review']) if job else None
        if not saved:
            raise ValueError('The editor worker has no matching durable review. No changes were started.')
        if saved.get('editor_commitment') is None:
            if credentials:
                raise ValueError('This review has no editor credential handoff. No changes were started.')
        else:
            try:
                key = bytes.fromhex(credentials.get('verifier',''))
            except (TypeError,ValueError):
                key = b''
            if len(key) != 32 or not hmac.compare_digest(manager_connections.commitment(key, job['operation_digest'], secret), saved['editor_commitment']):
                raise ValueError('The editor credential handoff does not match its admitted review. Review the current form again; no changes were started.')
    elif 'verifier' in credentials:
        raise ValueError('A native editor update cannot use web-review credential authority.')
    if 'editor' not in plan:
        if secret:
            raise ValueError('Editor credentials were supplied without an editor stage. No changes were started.')
        return None
    return candidate(state, plan['editor'], secret, hash_password=True)
