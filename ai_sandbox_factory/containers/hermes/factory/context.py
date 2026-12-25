"""One immutable Factory section per chat. Only changes go on subsequent turns."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

STATE = Path('/opt/pi-security/config/sandbox-state.json')
HEADER = 'Sandbox update: current Factory settings.'
MARK = re.compile(r'(?m)^Sandbox update: current Factory settings\. \[([0-9a-f]{16})\]$')


def _root():
    from hermes_constants import get_hermes_home
    return get_hermes_home() / 'factory-settings'


def _remember(path, data):
    """No conversation content. Commit once, also when two clients start together."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent) as tmp:
        json.dump(data, tmp)
        tmp.flush()
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass
    return json.loads(path.read_text())


def _baseline(session_id):
    return _root() / sha256(session_id.encode()).hexdigest()


def initial(info):
    # Hermes normally restores its frozen sections. A cold gateway can also
    # reconstruct the agent from history, so keep the original bytes then too.
    session_id = info.get('session_id')
    path = _baseline(session_id) if session_id else None
    if path and path.exists():
        return json.loads(path.read_text())['section']
    state = json.loads(STATE.read_text())
    values = state['values']
    section = (
        'You are Hermes in a Factory sandbox. Network: ' + values['Network'] +
        '. Workspace folders: ' + values['Folders'] + '\n' + state['securityGuidance'] +
        '\nWhen a message includes image pixels, inspect them directly. The path is a reference. '
        'Answer visual questions without vision_analyze or shell tools.')
    if not path:
        return section
    return _remember(path, {'section': section, 'values': values, 'revision': state['revision']})['section']


def _previous(history, baseline):
    # Look only in injected text, never in the user's own words. Following
    # history rather than a mutable last-seen flag handles undo and retries.
    for row in reversed(history):
        if row.get('role') != 'user':
            continue
        content = row.get('content')
        api = row.get('api_content')
        ask = (row.get('display_metadata') or {}).get('typed_ask')
        if isinstance(content, str) and isinstance(api, str) and api.startswith(content):
            injected = api[len(content):]
        elif isinstance(ask, str) and isinstance(content, str) and content.startswith(ask):
            injected = content[len(ask):]
        elif isinstance(ask, str) and isinstance(content, list):
            # Hermes appends notes after the image parts. Never parse the caption.
            last_image = max((i for i, part in enumerate(content)
                              if isinstance(part, dict) and part.get('type') == 'image_url'), default=-1)
            if last_image < 0:
                continue
            injected = '\n'.join(part['text'] for part in content[last_image + 1:]
                                 if isinstance(part, dict) and isinstance(part.get('text'), str))
        else:
            continue
        if matches := MARK.findall(injected):
            path = _root() / matches[-1]
            if path.exists():
                return json.loads(path.read_text())
    return baseline


def changes(session_id='', conversation_history=None, **kwargs):
    if not session_id or not (path := _baseline(session_id)).exists():
        return
    previous = _previous(conversation_history or [], json.loads(path.read_text()))
    state = json.loads(STATE.read_text())
    if previous['revision'] == state['revision']:
        return
    values, old = state['values'], previous['values']
    key = sha256(state['revision'].encode()).hexdigest()[:16]
    _remember(_root() / key, {'revision': state['revision'], 'values': values})
    fields = []
    for name in sorted(set(old) | set(values)):
        if values.get(name) != old.get(name):
            value = ' '.join(values.get(name, 'no longer configured').split())
            fields.append(f'{name}: {value if len(value) <= 120 else "updated"}')
    delta = '\n'.join(fields) or 'Sandbox guidance updated.'
    if len(delta) > 800:
        delta = 'Multiple settings changed.'
    return {'context': f'{HEADER} [{key}]\n{delta}\nSee /opt/sandbox/context.md for current access and guidance.'}
