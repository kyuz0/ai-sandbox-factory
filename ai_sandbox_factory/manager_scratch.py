"""Public scratch VM drafts and host manager actions."""

import re
from . import scratch_policy

ACTIONS = {f'scratch-{action}': f'{action.title()} scratch VM'
           for action in (*scratch_policy.ACTIONS, 'resize', 'recover')}
ACTIONS['scratch-network'] = 'Change VM connections'


def draft(value):
    """Keep unfinished number fields editable, accepting only public policy keys."""
    numbers = scratch_policy.SIZE
    if (not isinstance(value, dict)
            or value.keys() - {'enabled'} != {'allow', *numbers, 'internet', 'ports', 'auto_network'}
            or type(value.get('enabled', True)) is not bool
            or any(type(value[key]) is not bool for key in ('internet', 'auto_network'))
            or not isinstance(value['allow'], list)
            or any(action not in scratch_policy.ACTIONS for action in value['allow'])
            or any(type(value[key]) is not int and not (
                isinstance(value[key], str) and re.fullmatch('[0-9]{0,9}', value[key])) for key in numbers)):
        raise ValueError('Use the displayed actions and numeric limits for the scratch VM.')
    ports = value['ports']
    if not ((isinstance(ports, list) and all(type(port) is int for port in ports))
            or (isinstance(ports, str) and re.fullmatch('[0-9, ]*', ports))):
        raise ValueError('Enter workspace ports as numbers separated by commas.')
    return value


def policy(value):
    result = dict(draft(value))
    for key in scratch_policy.SIZE:
        if result[key] == '':
            raise ValueError('Enter CPU, memory and disk limits for the scratch VM.')
        result[key] = int(result[key])
    result['ports'] = _ports(result['ports'])
    return scratch_policy.normalize(result)


def _ports(ports):
    if isinstance(ports, str):
        ports = ports.strip()
        try:
            return [int(port) for port in ports.split(',')] if ports else []
        except ValueError:
            raise ValueError('Enter workspace ports as numbers separated by commas.') from None
    return ports


def review(state, body):
    from . import scratch
    params = body.get('params', {})
    if not isinstance(body['revision'], str) or not body['revision']:
        raise ValueError('Refresh scratch VM status before choosing an action.')
    if body['action'] == 'scratch-resize' and (
        not isinstance(params, dict) or set(params) != set(scratch_policy.SIZE)
    ):
        raise ValueError('Choose CPU, memory and disk limits for the scratch VM.')
    if body['action'] == 'scratch-network':
        if not isinstance(params, dict) or set(params) != {'internet', 'ports'}:
            raise ValueError('Choose internet access and workspace ports for the scratch VM.')
        params = {**params, 'ports': _ports(params['ports'])}
    return scratch.plan(state, body['action'].removeprefix('scratch-'), revision=body['revision'], **params)


def parent_revision(state):
    from . import scratch
    return scratch.status(state)['revision'] if scratch.present(state) else None


def check(state, plan):
    """A parent deletion review covers exactly the guest that was shown."""
    if 'scratch_revision' in plan and parent_revision(state) != plan['scratch_revision']:
        raise ValueError('The scratch VM changed. Review the current sandbox again.')
    if 'scratch' in plan:
        from . import scratch
        if scratch.status(state)['revision'] != plan['scratch']['revision']:
            raise ValueError('The scratch VM changed. Review the current VM again.')
