"""AWS profile selection and per-sandbox grants for the shared field renderer."""
from .... import aws_access, aws_profiles


def permissions(access):
    return '\n'.join(action + ' ' + resource for grant in access.get('grants', [])
                     for action in aws_access.permission_values(grant['Action'])
                     for resource in aws_access.permission_values(grant['Resource']))


def describe(config, state, *, library=None):
    from ....connector_controls import settings_revision
    from ....settings_controls import Field
    library = aws_profiles.entries() if library is None else library
    access = config.get('aws_access') or {}
    choices = [('Off', 'off')]
    if access:
        choices.append(('Current settings' + (' · ' + access['profile_name'] if access.get('profile_name') else ''), 'current'))
    choices.extend((value['profile_name'], key) for key, value in sorted(library.items(), key=lambda row: row[1]['profile_name'].casefold()))
    choices.append(('Configure for this sandbox', 'custom'))
    current = {**access, 'access_profile': 'current' if access else 'off', 'grants': permissions(access)}
    fields = (
        Field('access_profile', 'AWS access', 'select', choices=tuple(choices),
              help='Choose a saved access profile or configure this sandbox. Configuring this sandbox leaves saved profiles and other sandboxes unchanged.'),
        Field('profile', 'AWS profile on this computer', 'text'),
        Field('role', 'IAM role ARN', 'text'),
        Field('region', 'AWS region', 'text'),
        Field('grants', 'Allowed actions and resources', 'rows',
              help='Use an individual action, such as ec2:DescribeRegions, and a resource ARN or *. AWS also enforces the role’s permissions.'),
    )
    described = [field.describe(current, state) for field in fields]
    for field in described[1:]:
        field['visible_when'] = {'access_profile': 'custom'}
        if field['key'] == 'grants':
            field.update(value=[{'action': action, 'resource': resource} for grant in access.get('grants', [])
                                for action in aws_access.permission_values(grant['Action'])
                                for resource in aws_access.permission_values(grant['Resource'])],
                         columns=[{'key': 'action', 'label': 'AWS action', 'type': 'text'},
                                  {'key': 'resource', 'label': 'Resource', 'type': 'text'}],
                         add_label='Add permission', row_label='Permission')
    return {'fields': described, 'settings_revision': settings_revision(access, library),
            'facts': ([{'label': 'Current IAM role', 'value': access['role']},
                       {'label': 'Current AWS region', 'value': access['region']},
                       {'label': 'Current allowed actions and resources', 'value': permissions(access)}] if access else []),
            'help': 'Sign in with AWS CLI on the computer running Factory. The selected host profile must be allowed '
                    'to assume the IAM role. The host sign-in stays on your computer; a separate container signs '
                    'sandbox requests with a temporary role session.'}


def prepare(config, state, values, *, expected_revision=None):
    library = aws_profiles.entries()
    descriptor = describe(config, state, library=library)
    if expected_revision is not None and expected_revision != descriptor['settings_revision']:
        raise ValueError('AWS access or saved profiles changed. Discard edits and review the current settings before applying.')
    fields = descriptor['fields']
    known = {field['key']: field for field in fields}
    if not isinstance(values, dict) or values.keys() - known.keys():
        raise ValueError('AWS accepts only an access profile, host profile, IAM role, region and permissions. Reload the form.')
    for key, value in values.items():
        if key == 'grants':
            if not isinstance(value, list):
                raise ValueError('AWS permissions must be a list of actions and resources.')
            continue
        if not isinstance(value, str):
            raise ValueError(f'{known[key]["label"]} must be text.')
    selected = {**{field['key']: field['value'] for field in fields}, **values}
    choice = selected['access_profile']
    before = config.get('aws_access') or {}
    if choice == 'off':
        after = {}
    elif choice == 'current' and before:
        after = before
    elif choice == 'custom':
        grants = []
        for index, row in enumerate(selected['grants'], 1):
            if (not isinstance(row, dict) or set(row) != {'action', 'resource'}
                    or not all(isinstance(value, str) for value in row.values())):
                raise ValueError(f'AWS permission {index} needs an action and resource, such as ec2:DescribeRegions and *.')
            grants.append({'Action': row['action'].strip(), 'Resource': row['resource'].strip()})
        after = aws_access.settings({**{key: selected[key].strip() for key in ('profile', 'role', 'region')}, 'grants': grants})
    else:
        after = library.get(choice)
        if after is None:
            raise ValueError('The selected AWS access profile is no longer saved on this computer. Reload the form and choose a profile.')
    changes = {'aws_access': after} if after != before else {}
    summary = []
    if changes:
        def access_name(value):
            return (value.get('profile_name') or 'Configured for this sandbox') if value else 'Off'
        for label, old, new in (
            ('AWS access', access_name(before), access_name(after)),
            ('AWS profile on this computer', before.get('profile', ''), after.get('profile', '')),
            ('IAM role ARN', before.get('role', ''), after.get('role', '')),
            ('AWS region', before.get('region', ''), after.get('region', '')),
            ('Allowed actions and resources', permissions(before), permissions(after)),
        ):
            # A newly selected profile must show the complete grant at review,
            # including unchanged permissions, so its scope is not implicit.
            if old != new or (after and label == 'Allowed actions and resources'):
                summary.append({'label': label, 'before': old, 'after': new,
                                'type': 'textarea' if label == 'Allowed actions and resources' else 'text',
                                'expanded': True, 'choices': []})
    return {'operation': 'update', 'title': 'AWS', 'changes': changes, 'summary': summary}
