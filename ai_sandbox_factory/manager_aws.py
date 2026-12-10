"""Reviewed AWS profile Library actions; credentials remain with native owners."""
import re
import secrets
import time

from . import aws_access, aws_profiles, manager_jobs, manager_lifecycle, registry, settings_plan
from .manager_store import identifier
from .connectors.builtin.aws import browser as aws_browser
from .sandbox_options import SANDBOX_NAME

FIELDS = {'kind', 'action', 'key', 'baseline', 'name', 'profile', 'role', 'region', 'grants', 'targets'}


def revision(values, entries=None):
    entries = aws_profiles.entries() if entries is None else entries
    return manager_jobs.digest(entries.get(values['key']))


def safe_values(values):
    if not isinstance(values, dict) or values.keys() - FIELDS:
        raise ValueError('AWS profile drafts accept a name, host profile, IAM role, region, permissions and selected sandbox names. Credentials are not accepted.')
    result = dict(kind='aws', action='save', key='', baseline='', name='', profile='', role='', region='', grants=[], targets=[])
    result.update(values)
    if (result['kind'] != 'aws' or result['action'] not in ('save', 'apply')
            or any(not isinstance(value, str) for key, value in result.items() if key not in ('grants', 'targets'))):
        raise ValueError('Choose Save profile or Apply saved update and use text for the displayed profile fields.')
    if result['key']:
        identifier(result['key'])
    if result['baseline'] and not re.fullmatch('[0-9a-f]{64}', result['baseline']):
        raise ValueError('The saved AWS profile revision is invalid. Reopen its current entry; your draft is kept.')
    if any(not char.isprintable() for key, value in result.items() if key not in ('grants', 'targets') for char in value):
        raise ValueError('AWS profile fields must be single-line text without control characters.')
    grants = result['grants']
    if (not isinstance(grants, list) or any(not isinstance(row, dict) or set(row) != {'action', 'resource'}
            or any(not isinstance(value, str) for value in row.values()) for row in grants)):
        raise ValueError('Each AWS permission needs an action and resource text field.')
    if (not isinstance(result['targets'], list) or any(not isinstance(name, str) or not SANDBOX_NAME.fullmatch(name) for name in result['targets'])):
        raise ValueError('Select sandboxes by their listed names.')
    if any(not character.isprintable() for row in grants for value in row.values() for character in value):
        raise ValueError('AWS permission fields must be single-line text without control characters.')
    result['targets'] = sorted(set(result['targets']))
    return result


def values_for(key, profile):
    return {'kind': 'aws', 'action': 'save', 'key': key, 'baseline': manager_jobs.digest(profile),
            'name': profile['profile_name'], **{field: profile[field] for field in ('profile', 'role', 'region')},
            'grants': [{'action': action, 'resource': resource} for grant in profile['grants']
                       for action in aws_access.permission_values(grant['Action'])
                       for resource in aws_access.permission_values(grant['Resource'])], 'targets': []}


def title(values):
    return ('Apply saved AWS update' if values['action'] == 'apply' else 'Save AWS access profile') + ' · ' + (values['name'] or 'Untitled profile')


def metadata(application):
    from .settings_controls import Field
    entries = aws_profiles.entries()
    warnings = []
    assignments = aws_profiles.assignments(application.store.root, warnings=warnings)
    fields = aws_browser.describe({}, application.store.root, library=entries)['fields'][1:]
    for field in fields:
        field.pop('visible_when', None)
    control = {'id': 'aws-profile', 'label': 'AWS access profile', 'category': 'connectors',
               'fields': [Field('name', 'Profile name', 'text').describe({}, application.store.root), *fields]}
    return {'control': control, 'assignment_errors': [{**warning, 'error': manager_lifecycle.diagnostic(warning['error'])} for warning in warnings], 'profiles': [{'id': key, 'values': values_for(key, profile),
                         'pending': sorted(name for name, current in assignments.items() if current.get('profile_id') == key and current != profile)}
                        for key, profile in sorted(entries.items(), key=lambda item: item[1]['profile_name'].casefold())],
            'drafts': [{'id': row['id'], 'revision': row['revision'], 'label': title(row['sections'][0]['values'])}
                       for row in application.store.list('drafts') if row['name'] == '@library'
                       and row['sections'][0]['values'].get('kind') == 'aws']}


def selected_profile(values, entries):
    current = entries.get(values['key'])
    if values['key'] and (current is None or manager_jobs.digest(current) != values['baseline']):
        raise registry.RegistryChanged('This AWS profile changed after you opened it. Your draft is kept; reopen the current profile before saving or applying it.')
    if not values['key'] and values['baseline']:
        raise ValueError('A new AWS profile must not carry another entry’s saved revision.')
    if values['action'] == 'apply' and not current:
        raise ValueError('Choose the saved AWS profile to apply. Save a new profile before selecting its sandbox updates.')
    return current


def preview(application, draft, session):
    values = safe_values(draft['sections'][0]['values'])
    # Capture the native profile briefly; release the registry before inspecting containers.
    with registry.locked() as base:
        entries = aws_profiles.entries(base)
        current = selected_profile(values, entries)
        directory = str(base)
        if values['action'] == 'save':
            if values['targets']:
                raise ValueError('Save changes only the Library profile. Use Apply saved update to select sandboxes afterward.')
            name = values['name'].strip()
            if not name:
                raise ValueError('Enter a profile name.')
            values['name'] = name
            connection = aws_access.settings({**{key: values[key].strip() for key in ('profile', 'role', 'region')},
                'grants': [{'Action': row['action'].strip(), 'Resource': row['resource'].strip()} for row in values['grants']]})
            if any(key != values['key'] and entry['profile_name'].casefold() == name.casefold() for key, entry in entries.items()):
                raise ValueError('An AWS access profile already uses this name. Choose another name or edit its existing entry.')
            after = connection
        else:
            if {**values_for(values['key'], current), 'action': 'apply', 'targets': values['targets']} != values:
                raise ValueError('Apply saved update uses the saved profile exactly. Save your edited profile first, then select its sandbox updates.')
            after, name = current, current['profile_name']
    targets = []
    if values['action'] == 'apply':
        if not values['targets']:
            raise ValueError('Select at least one sandbox for this saved update.')
        pending = aws_profiles.pending(application.store.root, current, selected=values['targets'])
        for name in values['targets']:
            if name not in pending:
                raise ValueError(f'{name} no longer needs this saved AWS update. Refresh the profile and choose its current assignments.')
            with application.sandbox(name) as (state, instance, config):
                change = {'aws_access': current, 'expected_aws_access': pending[name]}
                review = application.service.preview_settings(name, change)
                if review['runtime_effect'] not in ('ready', 'none'):
                    raise ValueError(f'{name} needs separate AWS setup. Review its AWS connector in sandbox Settings before applying a Library update.')
                targets.append({'name': name, 'instance': instance, 'revision': review['revision'],
                                'changes': review['changes'], 'notes': review['notes']})
    plan = {'values': values, 'registry_dir': directory, 'local_source': None, 'before': current,
            'after': after, 'targets': targets, 'title': title(values),
            'completion': ('AWS access profile saved in Library. Existing sandbox grants are kept.' if values['action'] == 'save'
                           else 'The selected sandboxes received the saved AWS profile update.')}
    key = secrets.token_hex(16)
    saved = {'id': key, 'kind': 'library', 'root': application.store.identity, 'name': 'Library',
             'instance': application.store.identity, 'revision': manager_jobs.digest(current),
             'operation_digest': manager_jobs.digest(plan), 'session': manager_jobs.session_identity(session),
             'plan': plan, 'created': time.time()}
    application.store.put('reviews', key, saved)
    return {'id': key, 'title': plan['title'], 'values': values, 'before': current, 'after': after, 'targets': [{'name': target['name'], 'notes': target['notes']} for target in targets],
            'notes': ['The host AWS sign-in and private credentials stay on this computer.',
                      'Save changes only the Library entry; existing sandboxes keep their copies.' if values['action'] == 'save'
                      else 'Only the selected prepared sandboxes receive this update. No workspace or gateway replacement is authorized.'],
            'kept': ['Project files, private homes, saved chats and unrelated sandbox grants are kept.'],
            'registry_dir': directory, 'resolved_source': '', 'confirmation': ''}


def checked(store, saved):
    plan = saved['plan']
    values = safe_values(plan['values'])
    with registry.locked(expected_root=plan['registry_dir']) as base:
        current = selected_profile(values, aws_profiles.entries(base))
        if values['action'] == 'save' and any(key != values['key'] and profile['profile_name'].casefold() == values['name'].casefold()
                for key, profile in aws_profiles.entries(base).items()):
            raise registry.RegistryChanged('An AWS profile now uses the reviewed name. Keep the draft and choose another name before applying.')
        if current != plan['before'] or manager_jobs.digest(current) != saved['revision']:
            raise registry.RegistryChanged('The reviewed AWS profile changed. Keep the draft and review its current entry before applying.')
    return plan


def execute(store, job, saved, plan, steps):
    values = plan['values']
    if values['action'] == 'save':
        aws_profiles.save(values['name'], plan['after'], original=plan['before'], expected_root=plan['registry_dir'])
        return plan['completion']
    from .manager_application import Application
    failed = []
    application = Application(store.root)
    try:
        for target, step in zip(plan['targets'], steps[1:], strict=True):
            started = False
            try:
                checked(store, saved)
                with application.sandbox(target['name'], target['instance']) as (state, instance, config):
                    if settings_plan.revision(state) != target['revision']:
                        raise ValueError('Sandbox settings changed after review. Reopen the current profile assignments.')
                    current = application.service.preview_settings(target['name'], target['changes'])
                    if current['changes'] != target['changes'] or current['runtime_effect'] not in ('ready', 'none'):
                        raise ValueError('The prepared AWS installation changed after review. Reopen this sandbox’s AWS settings.')
                    step['status'] = 'running'
                    manager_jobs.publish(store, job['id'], {'status': 'running', 'steps': steps})
                    started = True
                    application.service.update_settings(target['name'], target['changes'], print, revision=target['revision'])
                step['status'] = 'completed'
            except BaseException as error:
                step.update(status='uncertain' if started else 'failed', error=manager_lifecycle.diagnostic(str(error)))
                if started:
                    raise registry.RegistryUncertain('The AWS update for ' + target['name'] + ' returned an error after execution began. Its outcome needs inspection; remaining targets were not started.') from error
                if not isinstance(error, Exception):
                    raise
                failed.append(target['name'])
            manager_jobs.publish(store, job['id'], {'status': 'running', 'steps': steps})
    finally:
        application.close()
    if failed:
        raise ValueError('Could not update ' + ', '.join(failed) + '. Other completed updates are recorded separately. Refresh assignments before a new review.')
    return plan['completion']
