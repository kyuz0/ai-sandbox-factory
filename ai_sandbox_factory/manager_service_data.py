"""Browser selections for the native retained-service-data operations."""
import copy
import os
from pathlib import Path

from . import manager_jobs, profile_services, sandbox, service_data
from .manager_store import identifier

ACTIONS = {'service-data-export': 'Export saved service data',
           'service-data-restore': 'Restore saved service data'}
FIELDS = {'action', 'saved', 'volume', 'service', 'directory', 'filename'}


def values(value):
    if (not isinstance(value, dict) or value.keys() != FIELDS
            or any(not isinstance(item, str) or len(item) > 4096
                   or any(ord(c) < 32 or ord(c) == 127 for c in item) for item in value.values())
            or value['action'] not in ACTIONS):
        raise ValueError('Choose a saved service copy and the displayed export or restore fields.')
    return value


def metadata(application, name, body):
    if set(body) != {'instance'}:
        raise ValueError('Choose the saved sandbox instance whose retained data you want to read.')
    with application.sandbox(name, identifier(body['instance'])) as (_, generation, config):
        selected = profile_services.selected(config)
        rows = [{**copy.deepcopy(row), 'targets': [key for key, spec in selected.items()
                if row['volumes'].keys() <= spec['volumes'].keys()]}
                for row in service_data.entries(config)]
        return {'name': name, 'instance': generation, 'entries': rows, 'directory': str(Path.home()),
                'drafts': [row for row in application.store.list('drafts')
                           if row['name'] == '@service-data:' + name and row['instance'] == generation]}


def save_draft(application, name, body):
    if set(body) != {'id', 'instance', 'revision', 'values'}:
        raise ValueError('Save the service-data draft with its ID, revision and sandbox instance.')
    application.draft_target(name, body['instance'])
    return application.store.save_draft(body['id'], name='@service-data:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'service-data', 'values': values(body['values'])}])


def _destination(store, selected):
    from . import manager_transfers
    leaf = selected['filename']
    if not leaf or Path(leaf).name != leaf or '\\' in leaf or Path(leaf).suffix.lower() != '.tar':
        raise ValueError('Choose a single new archive filename ending in .tar.')
    parent = manager_transfers._external(store, selected['directory'])
    with manager_transfers._directory(parent) as fd:
        try:
            os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return {'path': str(parent / leaf), 'parent': manager_transfers._identity(os.fstat(fd))}
    raise ValueError('A file already exists there. Choose another archive filename.')


def reviewed(store, config, selected):
    selected = values(selected)
    entry = service_data._entry(config, identifier(selected['saved']))
    binding = {'values': copy.deepcopy(selected), 'entry': copy.deepcopy(entry)}
    if selected['action'] == 'service-data-export':
        service_data._source(config, entry, selected['volume'])
        binding['destination'] = _destination(store, selected)
        notes = [f'Export {entry["service"]} volume {selected["volume"]} saved at {entry["time"]}.',
                 'Write a new .tar archive to ' + binding['destination']['path'] + '.',
                 'Saved volumes and running services stay unchanged. Existing files are never overwritten.']
    else:
        target = selected['service']
        spec = profile_services.selected(config).get(target)
        if spec is None or not entry['volumes'].keys() <= spec['volumes'].keys():
            raise ValueError('Choose a current service that declares every saved volume key. Export remains available if no service matches.')
        for key in entry['volumes']:
            service_data._source(config, entry, key)
        for key in spec['volumes']:
            service_data._owned(config, profile_services.data_volume(config, target, key))
        current = sandbox.inspect(config, profile_services.container(config, target))
        if not current:
            raise ValueError('Start the sandbox to initialize the selected service before restoring its saved data.')
        binding['target'] = manager_jobs.digest(spec)
        notes = [f'Restore {entry["service"]} data saved at {entry["time"]} into {target}.',
                 'Factory stops this service during restore and keeps its current data as a new saved recovery copy.',
                 'Its current image and connection settings are kept; that image must be able to read the saved data format.',
                 'Factory starts the restored service for its health check, then keeps its previous running or stopped state.',
                 'Other services, project files and coding-agent sessions stay unchanged.']
        notes.extend(f'{key}: saved {item["target"]} → {target} {spec["volumes"][key]}'
                     for key, item in entry['volumes'].items())
        if target != entry['service']:
            notes.append('Passwords inside the saved data come from the source service and may differ from the target connection settings.')
    return binding, notes


def check(store, plan, config):
    if plan['action'] in ACTIONS:
        binding, _ = reviewed(store, config, plan['service_data']['values'])
        if binding != plan['service_data']:
            raise ValueError('The saved service data, restore target or export destination changed. Review the current selection again.')


def execute(plan, service, name, log):
    selected = plan['service_data']['values']
    args = [plan['action'], name, '--saved', selected['saved']]
    if plan['action'] == 'service-data-export':
        from . import manager_transfers
        # Engine clients cannot use the manager worker's directory descriptor.
        # Export privately, then use the existing held-directory publisher.
        with manager_transfers._output(plan['service_data']['destination'], plan['action'], descriptor=False) as path:
            service.run_update([*args, '--volume', selected['volume'], '--output', str(path)], log, None)
    else:
        args.extend(['--service', selected['service']])
        # The same native receiver and rollback owner as the terminal interface.
        service.run_update(args, log, None)
