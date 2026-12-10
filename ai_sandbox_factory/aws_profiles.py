"""Reusable AWS access profiles and the snapshots assigned to sandboxes."""

import json
import uuid

from . import aws_access, registry

LIBRARY_FILE = 'aws-access-profiles.json'


def profile_label(current):
    return current.get('profile_name') or current.get('profile', 'Off')


def entries(base=None):
    path = (base or registry.root()) / LIBRARY_FILE
    try:
        values = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(values, dict):
        raise ValueError('Could not read saved AWS access profiles.')
    for key, value in values.items():
        if not isinstance(value, dict) or value.get('profile_id') != key:
            raise ValueError('Could not read a saved AWS access profile.')
        aws_access.settings(value)
    return values


def save(name, connection, *, original=None, expected_root=None):
    name = name.strip()
    if not name or not name.isprintable():
        raise aws_access.InvalidSetting('name', 'Enter a profile name on one line.')
    key = original['profile_id'] if original else uuid.uuid4().hex
    value = aws_access.settings({**connection, 'profile_id': key, 'profile_name': name})
    with registry.locked(**({'expected_root': expected_root} if expected_root is not None else {})) as base:
        values = entries(base)
        if original and values.get(key) != original:
            raise ValueError('Another edit changed this profile. Reopen it before saving.')
        if any(other != key and row['profile_name'].casefold() == name.casefold() for other, row in values.items()):
            raise aws_access.InvalidSetting('name', 'An AWS access profile already uses this name.')
        values[key] = value
        registry.write_registry(base, values, filename=LIBRARY_FILE)
    return value


def assignments(state_root, *, selected=None, warnings=None):
    """Read saved grants once, optionally retaining healthy entries after an error."""
    found = {}
    for path in sorted(state_root.glob('*/config.json')):
        name = path.parent.name
        if selected is not None and name not in selected:
            continue
        try:
            config = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(config, dict):
                raise ValueError('Saved sandbox configuration must be a JSON object.')
            if config.get('name') != name:
                continue
            current = config.get('aws_access') or {}
            if not isinstance(current, dict):
                raise ValueError('Saved AWS access must be a JSON object.')
            aws_access.settings(current)
            found[name] = current
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            if warnings is None:
                raise
            warnings.append({'name': name, 'error': str(error)})
    return found


def pending(state_root, profile, *, selected=None):
    """Read assignments from disk, including stopped sandboxes."""
    return {name: current for name, current in assignments(state_root, selected=selected).items()
            if current.get('profile_id') == profile['profile_id'] and current != profile}


def apply_selected(service, profile, selected, log):
    failed = []
    for name, previous in selected.items():
        try:
            service.update_settings(name, {'aws_access': profile, 'expected_aws_access': previous}, log)
        except (OSError, ValueError) as exc:
            log(f'{name} · {exc}')
            failed.append(name)
        else:
            log(f'{name} · Updated')
    if failed:
        raise ValueError('Could not update ' + ', '.join(failed) + '. Reopen the profile to retry.')
