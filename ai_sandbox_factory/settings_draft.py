"""Session-owned settings drafts and exact-job completion reconciliation."""
import copy


def sections(descriptors):
    for descriptor in descriptors:
        yield descriptor
        yield from sections(descriptor.get('children', []))


def defaults(descriptor):
    result = {field['key']: copy.deepcopy(field['value']) for field in descriptor.get('fields', [])}
    if 'settings_revision' in descriptor:
        result['settings_revision'] = descriptor['settings_revision']
    return result


def endpoint(identifier, values):
    from . import web_access
    provider = identifier.removeprefix('search-provider:')
    if provider not in web_access.SERVICES:
        return None
    return values.get('endpoint') or web_access.provider_settings(provider, {})['endpoint']


class Draft:
    """Keep edits independently of their rendered screens and detached worker."""
    def __init__(self, descriptors):
        self.descriptors = descriptors
        self.base = {row['id']: defaults(row) for row in sections(descriptors)}
        self.edits = {}
        self.buffers = {}
        self.stamps = {}
        self.staged = set()
        self.warning = ''
        self.key_bindings = {}
        self.discovery = None
        self.submitted = None
        self.result = None

    def values(self, identifier):
        return copy.deepcopy(self.edits.get(identifier, self.buffers.get(identifier, self.base[identifier])))

    def change(self, identifier, values, *, stage=False):
        previous = self.values(identifier)
        if (identifier.startswith('search-provider:') and values.get('endpoint') != previous.get('endpoint')
                and ((values.get('api_key') and values.get('api_key') == previous.get('api_key'))
                     or values.get('remove_key') and previous.get('remove_key'))):
            values = {**values,
                      **({'api_key':''} if values.get('api_key') == previous.get('api_key') else {}),
                      **({'remove_key':False} if previous.get('remove_key') else {})}
            self.warning = 'The search endpoint changed. Re-enter its API key for the selected endpoint.'
        for field in ('api_key', 'remove_key'):
            if values.get(field) != previous.get(field):
                self.key_bindings.setdefault(identifier, {})[field] = endpoint(identifier, values) if values.get(field) else None
        if values == self.values(identifier) and (not stage or identifier in self.staged):
            return
        self.stamps[identifier] = self.stamps.get(identifier, 0) + 1
        if stage:
            self.staged.add(identifier)
        in_flight = self.submitted and identifier in self.submitted['edits']
        if values == self.base[identifier] and not stage and not in_flight:
            self.edits.pop(identifier, None)
        else:
            self.edits[identifier] = copy.deepcopy(values)

    def discard(self, identifier):
        self.edits.pop(identifier, None)
        self.buffers.pop(identifier, None)
        self.staged.discard(identifier)
        self.key_bindings.pop(identifier, None)
        current = next((row for row in sections(self.descriptors) if row['id'] == identifier), None)
        if current:
            self.base[identifier] = defaults(current)
        self.stamps[identifier] = self.stamps.get(identifier, 0) + 1

    def forms(self):
        result = []
        metadata = {row['id']:row for row in sections(self.descriptors)}
        for key, value in self.edits.items():
            fields = {field['key']:field for field in metadata.get(key, {}).get('fields', [])}
            explicit_action = bool(metadata.get(key, {}).get('action'))
            selected = {field:copy.deepcopy(item) for field,item in value.items()
                        if (key in self.staged or explicit_action or field == 'settings_revision' or item != self.base[key].get(field))
                        and all(value.get(source) == expected for source,expected in fields.get(field, {}).get('visible_when', {}).items())}
            result.append({'section':key, 'values':selected})
        return result

    def refresh(self, descriptors):
        if self.discovery:
            parent = next((row for row in descriptors if row['id'] == 'skills'), None)
            if parent and not any(row['id'] == self.discovery['descriptor']['id'] for row in parent.get('children', [])):
                parent['children'].append(self.discovery['descriptor'])
        self.descriptors = descriptors
        for row in sections(descriptors):
            if row['id'] not in self.edits:
                self.base[row['id']] = defaults(row)

    def launched(self, job, plan):
        self.submitted = {'job': job['id'], 'plan': copy.deepcopy(plan),
                          'edits': copy.deepcopy(self.edits), 'stamps': dict(self.stamps),
                          'key_bindings':copy.deepcopy(self.key_bindings)}
        self.result = copy.deepcopy(job)

    def reconcile(self, descriptors, result):
        submitted = self.submitted
        if not submitted or result['id'] != submitted['job']:
            return False
        self.result = copy.deepcopy(result)
        if result['status'] == 'running':
            return False
        outcomes = {step['id']: step['status'] for step in result.get('steps', [])}
        current = {row['id']: defaults(row) for row in sections(descriptors)}
        for key, previous in submitted['edits'].items():
            required = submitted['plan']['section_steps'].get(key, [])
            if not required:
                continue
            completed = all(outcomes.get(step) == 'completed' for step in required)
            committed = outcomes.get('configuration') == 'completed' and 'configuration' in required
            if not (completed or committed):
                selected = self.edits.get(key)
                if selected and key in current and endpoint(key, current[key]) != endpoint(key, self.base[key]):
                    for field in ('api_key','remove_key'):
                        original_binding = submitted['key_bindings'].get(key, {}).get(field)
                        binding = self.key_bindings.get(key, {}).get(field)
                        if selected.get(field) and binding == original_binding:
                            selected[field] = '' if field == 'api_key' else False
                            self.warning = 'The search endpoint changed. Re-enter its API key or review key removal for the current endpoint before applying.'
                continue
            newer = self.stamps.get(key) != submitted['stamps'].get(key)
            selected = self.edits.get(key)
            if key not in current:
                if completed and not newer:
                    self.discard(key)
                    if key.startswith('skills-candidates:'):
                        self.discovery = None
                continue
            # A subsequent explicit discard must not recreate the old draft.
            if selected is None:
                self.base[key] = current[key]
                continue
            remaining = {} if completed else {field: previous[field] for field in ('api_key', 'remove_key')
                if previous.get(field) and outcomes.get('save-keys') != 'completed'}
            if newer:
                remaining.update({field: value for field, value in selected.items()
                                  if field != 'settings_revision' and value != previous.get(field)})
            if remaining.get('api_key') or remaining.get('remove_key'):
                # A delayed result cannot carry a password to another endpoint,
                # including one selected by another client before this poll.
                for field in ('api_key','remove_key'):
                    if not remaining.get(field):
                        continue
                    old_binding = submitted['key_bindings'].get(key, {}).get(field, endpoint(key, previous))
                    binding = self.key_bindings.get(key, {}).get(field, old_binding)
                    inherited = binding == old_binding
                    actual = endpoint(key, current[key])
                    proposed = endpoint(key, {**current[key], **remaining})
                    if binding != proposed or inherited and binding != actual:
                        remaining.pop(field, None)
                        self.warning = 'The search endpoint changed. Re-enter its API key or review key removal for the current endpoint before applying.'
            self.base[key] = current[key]
            updated = {**current[key], **remaining}
            if updated == current[key]:
                self.edits.pop(key, None)
                self.staged.discard(key)
            else:
                self.edits[key] = updated
        self.refresh(descriptors)
        self.submitted = None
        return True
