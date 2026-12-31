"""A shared settings draft, grouped review and detached Apply for the terminal."""
import asyncio
import copy
import secrets
import time

from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, Label, OptionList, Select, Static, TextArea
from rich.text import Text

from . import network_ui, settings_catalog, voice_output
from .voice_input_ui import OutputDiscovery
from .image_generation_ui import ImageDiscovery
from .scratch_ui import ScratchFields
from . import browser_features, settings_batch, settings_controls, settings_draft, settings_jobs
from .tui_widgets import (Bullet, Checkbox, Command, Details, Feedback, WrappingCollapsible,
                          active_ui_owner, live_event_control, live_ui_owner)


def interrupted_result(identifier, receipt):
    result = copy.deepcopy(receipt or {'id':identifier, 'steps':[]})
    result.update(status='interrupted', error='The settings worker no longer owns the update slot. '
                  'The result of unfinished stages is unknown. Check the current settings and explicitly review remaining changes before retrying.')
    for step in result['steps']:
        if step['status'] == 'running':
            step['status'] = 'uncertain'
    return result


class Field(Vertical):
    """Render the same finite field descriptor used by the browser."""
    DEFAULT_CSS = '''
    Field { height:auto; margin:0 0 1 0; }
    Field Input, Field Select { width:1fr; }
    Field TextArea { height:5; }
    Field .field-choices, Field .field-rows, Field .field-row { height:auto; }
    Field .field-row { border:solid $panel; padding:0 1; margin:0 0 1 0; }
    Field .field-buttons { height:auto; }
    Field .field-buttons Button { width:auto; min-width:8; margin:0 1 0 0; }
    Field .choice-heading { text-style:bold; }
    '''

    def __init__(self, descriptor, value):
        super().__init__()
        self.descriptor = descriptor
        self.initial = copy.deepcopy(value)
        self._rows = []

    def compose(self):
        field, value = self.descriptor, self.initial
        kind = field['type']
        if kind == 'scratch_vm':
            yield ScratchFields({'scratch_vm': field['value']}, value=value, name=self.screen.sandbox_name,
                                remembered=self.screen.scratch_actions, provisioned=field.get('provisioned', False))
        elif kind == 'checkbox':
            yield Checkbox(field['label'], value=bool(value), id='field-value')
        else:
            yield Label(field['label'], markup=False)
            if kind == 'select':
                choices = field['choices']
                if value not in {item for _, item in choices}:
                    choices = [('Saved choice unavailable', value), *choices]
                yield Select(choices, value=value, allow_blank=False, id='field-value')
            elif kind == 'textarea':
                yield TextArea(str(value or ''), id='field-value')
            elif kind == 'multi':
                if field.get('choices'):
                    yield Input(placeholder='Filter choices', id='field-filter')
                yield from self.choices(value)
            elif kind == 'rows':
                with Vertical(classes='field-rows'):
                    for row in value or []:
                        child = self.row(row)
                        self._rows.append(child)
                        yield child
                yield Button(field.get('add_label', 'Add row'), id='field-add')
            else:
                yield Input(str(value or ''), password=kind == 'password', id='field-value',
                            placeholder=field.get('placeholder', ''))
        if field.get('help'):
            with WrappingCollapsible(title='More information', collapsed=True):
                yield Static(field['help'], markup=False)

    def choices(self, value):
        field = self.descriptor
        groups = field.get('groups') or [{'id':'all', 'label':'', 'values':[key for _, key in field['choices']]}]
        for group in groups:
            with Vertical(classes='field-choices'):
                if group['label']:
                    yield Label(group['label'], classes='choice-heading', markup=False)
                with Horizontal(classes='field-buttons'):
                    yield Button('Select all', name='select-all')
                    yield Button('Clear all', name='clear-all')
                for label, key in field['choices']:
                    if key in group['values']:
                        choice = Checkbox(label, value=key in value)
                        choice.choice_key = key
                        yield choice
        if not field['choices']:
            yield Static(field.get('empty_label', 'No choices available.'), markup=False)

    def row(self, value):
        columns = self.descriptor['columns']
        children = [Field({**column, 'value':value.get(column['key'], column.get('default', ''))},
                          value.get(column['key'], column.get('default', ''))) for column in columns]
        return Vertical(*children, Button('Remove row', name='remove-row'), classes='field-row')

    def value(self):
        kind = self.descriptor['type']
        if kind == 'scratch_vm':
            return self.query_one(ScratchFields).policy
        if kind == 'multi':
            return [choice.choice_key for choice in self.query(Checkbox) if choice.value]
        if kind == 'rows':
            return [{child.descriptor['key']: child.value() for child in row.children if isinstance(child, Field)}
                    for row in self._rows]
        control = self.query_one('#field-value')
        value = control.text if kind == 'textarea' else control.value
        if kind == 'number':
            try:
                return int(value)
            except ValueError:
                return value  # The owning adapter supplies the field-specific error.
        return value

    def conditional(self, values):
        conditions = self.descriptor.get('visible_when', {})
        self.display = all(values.get(key) == value for key, value in conditions.items())
        if self.descriptor['key'] == 'voice_output_voice' and voice_output.language_choice(
                values.get('voice_output_source'), values.get('voice_output_model')):
            self.display = False
        self.disabled = bool(self.descriptor.get('depends') and not values.get(self.descriptor['depends']))
        for row in self._rows:
            children = [child for child in row.children if isinstance(child, Field)]
            selected = {child.descriptor['key']:child.value() for child in children}
            for child in children:
                child.conditional(selected)

    @on(Input.Changed, '#field-filter')
    def filter(self, event):
        event.stop()
        if not live_event_control(self, event.input):
            return
        text = event.value.casefold()
        for choice in self.query(Checkbox):
            choice.display = text in str(choice.label).casefold()

    @on(Button.Pressed)
    async def buttons(self, event):
        if not live_event_control(self, event.button):
            return
        action = event.button.name or event.button.id
        if action not in ('select-all', 'clear-all', 'field-add', 'remove-row'):
            return
        event.stop()
        if action in ('select-all', 'clear-all'):
            for choice in event.button.parent.parent.query(Checkbox):
                if choice.display:
                    choice.value = action == 'select-all'
        elif action == 'field-add':
            child = self.row({})
            await self.query_one('.field-rows').mount(child)
            if not live_ui_owner(self):
                return
            self._rows.append(child)
        else:
            row = event.button.parent
            if row not in self._rows:
                return
            self._rows.remove(row)
            await row.remove()
        if live_ui_owner(self):
            self.screen.capture()


def value_text(value, change):
    if isinstance(value, bool):
        return 'On' if value else 'Off'
    choices = {key:label for label, key in change.get('choices', [])}
    if isinstance(value, list):
        return ', '.join(str(choices.get(item, item)) for item in value) or 'None'
    return str(choices.get(value, value) if value is not None else '') or 'None'


class Review(Screen):
    BINDINGS = [('escape', 'back', 'Back')]
    DEFAULT_CSS = 'Review .review-subheading { text-style:bold; margin-left:1; }'

    def __init__(self, owner, plan):
        super().__init__(classes='bounded-form')
        self.owner, self.plan = owner, plan

    def compose(self):
        yield Header()
        yield Label('Review settings changes · ' + self.owner.sandbox_name, classes='title focused-settings-title')
        with VerticalScroll(classes='form spaced-form-fields'):
            yield from self.groups(self.plan.get('review_groups', self.plan['groups']))
            profile = self.plan.get('profile', {})
            for key, label in (('added_services','Services to add'), ('replaced_services','Services to replace'),
                               ('removed_services','Services to remove'), ('retained_volumes','Service data kept for recovery'),
                               ('shared_with','Profile folder shared with')):
                if profile.get(key):
                    yield Details([(label, ', '.join(profile[key]))])
            if profile.get('diff'):
                with WrappingCollapsible(title='Profile file changes', collapsed=True):
                    yield Static(profile['diff'], markup=False)
            yield Label('What will happen', classes='section-heading')
            for note in self.plan['notes']:
                yield Bullet(note)
            if self.plan.get('information') or self.plan.get('instructions'):
                with WrappingCollapsible(title='More information', collapsed=True):
                    for line in self.plan.get('information', []):
                        yield Bullet(line)
                    if self.plan.get('instructions'):
                        yield Label('Instructions for the coding agent')
                        yield Static('\n\n'.join(self.plan['instructions']), markup=False)
            yield Feedback('', id='review-error', classes='error')
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='review-back')
            yield Button('Apply changes', id='review-apply', variant='primary',
                         disabled=self.plan['runtime_effect'] == 'none')
        yield Footer()

    def groups(self, groups, *, nested=False):
        for group in groups:
            yield Label(group['label'], classes='section-heading' if not nested else 'review-subheading', markup=False)
            if group.get('children') is not None:
                yield from self.groups(group['children'], nested=True)
            for change in group.get('changes', []):
                after = value_text(change.get('after'), change)
                if change.get('type') == 'packages':
                    yield Details([(change['label'], after)])
                else:
                    yield Details([(change['label'] + ' · Current', value_text(change.get('before'), change)),
                                   ('Proposed', after)])

    def action_back(self):
        self.app.pop_screen()

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if not live_event_control(self, event.button) or not active_ui_owner(self):
            return
        if event.button.id == 'review-back':
            self.action_back()
        elif event.button.id == 'review-apply' and not event.button.disabled:
            self.owner.launch(self)


class SettingsWorkspace(Screen):
    """Keep one draft while navigating the shared settings categories."""
    BINDINGS = [('escape', 'back', 'Back')]
    DEFAULT_CSS = '''
    SettingsWorkspace #settings-body { height:1fr; }
    SettingsWorkspace #settings-sections { width:26; height:1fr; border-right:solid $panel; }
    SettingsWorkspace #settings-fields { width:1fr; padding:0 1; }
    SettingsWorkspace .settings-field-group { height:auto; }
    SettingsWorkspace #section-buttons { height:auto; }
    SettingsWorkspace #section-buttons Button { width:auto; }
    SettingsWorkspace #settings-footer { height:auto; padding:0 1; }
    SettingsWorkspace #settings-footer .dialog-actions { height:auto; }
    SettingsWorkspace #settings-footer Button { width:auto; min-width:10; }
    '''

    def __init__(self, name, *, initial=None):
        super().__init__()
        self.scratch_actions = []
        self.sandbox_name = name
        self.initial = initial
        self.model = None
        self.current = None
        self.fields = []
        self._render_owner = None
        self._section_revision = 0
        self._review_owner = None
        self._discover_owner = None
        self._refreshing = False

    def compose(self):
        yield Header()
        yield Label('Sandbox settings · ' + self.sandbox_name, classes='title focused-settings-title')
        with Horizontal(id='settings-body'):
            yield OptionList(id='settings-sections')
            yield VerticalScroll(id='settings-fields')
        with Vertical(id='settings-footer'):
            yield Feedback('', id='settings-message')
            with Horizontal(classes='dialog-actions'):
                yield Button('Close', id='settings-close')
                yield Button('Discard section', id='settings-discard')
                yield Button('Review changes', id='settings-review', variant='primary', disabled=True)
        yield Footer()

    async def on_mount(self):
        cache = getattr(self.app, '_settings_drafts', None)
        if cache is None:
            self.app._settings_drafts = cache = {}
        self.model = cache.get(self.sandbox_name)
        state = self.app.state_root / self.sandbox_name
        # The state directory's identity changes when a saved sandbox is
        # deleted and recreated, even if its display name is reused.
        try:
            stat = state.stat()
            identity = (stat.st_dev, stat.st_ino)
        except FileNotFoundError:
            identity = None
        if self.model and getattr(self.model, 'instance', None) != identity:
            self.model = None
        if self.model is None:
            try:
                config = await asyncio.to_thread(self.app.service.config, self.sandbox_name)
                descriptors = await asyncio.to_thread(settings_controls.describe_host, config, self.app.state_root / self.sandbox_name)
            except (OSError, ValueError) as error:
                if live_ui_owner(self):
                    self.query_one('#settings-message', Feedback).update(str(error))
                return
            if not live_ui_owner(self):
                return
            self.model = cache[self.sandbox_name] = settings_draft.Draft(descriptors)
            self.model.instance = identity
        else:
            try:
                config = await asyncio.to_thread(self.app.service.config, self.sandbox_name)
                descriptors = await asyncio.to_thread(settings_controls.describe_host, config, state)
            except (OSError, ValueError) as error:
                if live_ui_owner(self):
                    self.query_one('#settings-message', Feedback).update(str(error))
                return
            if not live_ui_owner(self):
                return
            self.model.refresh(descriptors)
        self.navigation()
        identifiers = [row['id'] for row, _ in self.rows()]
        await self.show_section(self.initial if self.initial in identifiers else identifiers[0])
        self.set_interval(1, self.poll)
        self.poll()

    def rows(self):
        def walk(rows, depth=0):
            for row in rows:
                yield row, depth
                yield from walk(row.get('children', []), depth + 1)
        return list(walk(self.model.descriptors))

    def navigation(self):
        view = self.query_one('#settings-sections', OptionList)
        old = view.highlighted
        view.clear_options()
        for row, depth in self.rows():
            label = Text('  ' * depth + row['label'])
            if any(child['id'] in self.model.edits for child in settings_draft.sections([row])):
                label.append(' · Changed', style='bold')
            view.add_option(label)
        if old is not None and old < view.option_count:
            view.highlighted = old
        self.query_one('#settings-review', Button).disabled = (not self.model.edits or self._review_owner is not None
            or self._discover_owner is not None or self.model.submitted is not None)
        self.query_one('#settings-discard', Button).disabled = self.current not in self.model.edits
        for action in self.query('#settings-section-action'):
            action.disabled = self._review_owner is not None or self._discover_owner is not None

    def capture(self):
        if self.current is None or self._render_owner is not None or not live_ui_owner(self):
            return
        descriptor = next(row for row, _ in self.rows() if row['id'] == self.current)
        values = {**self.model.values(self.current), **{field.descriptor['key']:field.value() for field in self.fields}}
        for group in descriptor.get('groups', []):
            if group.get('state_field'):
                self.query_one('#settings-group-' + group['id'], WrappingCollapsible).title = (
                    group['label'] + ' · ' + ('On' if values[group['state_field']] else 'Off'))
        if self.current == 'network':
            self.query_one('#mode-description', Static).update(settings_catalog.NETWORK_HELP[values['network']])
        for field in self.fields:
            field.conditional(values)
        if 'image_generation' in values:
            for discovery in self.query(ImageDiscovery):
                discovery.refresh_target(values)
        if 'voice_output' in values:
            for discovery in self.query(OutputDiscovery):
                discovery.display = bool(values['voice_output'])
                discovery.refresh_target(values)
        if descriptor.get('action') not in ('discover-skills', 'profile-fork', 'profile-apply'):
            self.model.change(self.current, values)
            selected = self.model.values(self.current)
            for field in self.fields:
                if field.descriptor['key'] == 'api_key' and selected.get('api_key', '') != field.value():
                    control = field.query_one(Input)
                    with control.prevent(Input.Changed):
                        control.value = selected.get('api_key', '')
                elif field.descriptor['key'] == 'remove_key' and selected.get('remove_key', False) != field.value():
                    control = field.query_one(Checkbox)
                    with control.prevent(Checkbox.Changed):
                        control.value = selected.get('remove_key', False)
            self.navigation()
        else:
            # Profile changes are staged explicitly; source discovery is not an Apply.
            self._action_values = values
            if self.current in self.model.edits:
                self.model.change(self.current, values, stage=True)
                self.navigation()
            else:
                self.model.buffers[self.current] = copy.deepcopy(values)

    @on(Input.Changed)
    @on(Select.Changed)
    @on(Checkbox.Changed)
    @on(ScratchFields.Changed)
    @on(TextArea.Changed)
    def changed(self, event):
        control = getattr(event, 'control', None)
        if control is not None and live_event_control(self, control):
            self.capture()

    @on(OptionList.OptionSelected, '#settings-sections')
    async def selected(self, event):
        event.stop()
        view = event.option_list
        if (not active_ui_owner(self) or not live_event_control(self, view)
                or not 0 <= event.option_index < view.option_count
                or view.get_option_at_index(event.option_index) is not event.option):
            return
        self.capture()
        await self.show_section(self.rows()[event.option_index][0]['id'])

    async def show_section(self, identifier):
        self._section_revision += 1
        if identifier != self.current:
            self._discover_owner = None
        owner = self._render_owner = object()
        target = self.query_one('#settings-fields', VerticalScroll)
        await target.remove_children()
        if not live_ui_owner(self) or self._render_owner is not owner:
            return
        self.current, self.fields = identifier, []
        row = next(row for row, _ in self.rows() if row['id'] == identifier)
        values = self.model.values(identifier)
        children = [] if identifier == 'network' else [Label(row['label'], markup=False, classes='section-heading')]
        if row.get('facts'):
            children.append(Details([(fact['label'], str(fact['value'])) for fact in row['facts']]))
        containers = {}
        for group in row.get('groups', []):
            edited = any(values.get(field['key']) != field['value'] for field in row.get('fields', [])
                         if field.get('group') == group['id'])
            title = group['label']
            if group.get('state_field'):
                title += ' · ' + ('On' if values[group['state_field']] else 'Off')
            group_view = WrappingCollapsible(title=title, collapsed=group.get('collapsed', False) and not edited,
                                            id='settings-group-' + group['id'])
            containers[group['id']] = group_view
        descriptors = row.get('fields', [])
        if identifier == 'destinations' and 'network' in self.model.base:
            mode = self.model.values('network')['network']
            if mode == 'public-web':
                descriptors = [field for field in descriptors if field['key'] != 'website_groups']
            elif mode == 'unrestricted':
                descriptors = []
                children.append(Static('Choose a gateway mode in Network mode to edit allowed destinations.'))
        for descriptor in descriptors:
            field = Field(descriptor, values.get(descriptor['key'], descriptor['value']))
            self.fields.append(field)
            group = containers.get(descriptor.get('group'))
            if group is None:
                children.append(field)
            else:
                group.compose_add_child(field)
                if group not in children:
                    children.append(group)
        if identifier == 'network':
            children.extend([Static(id='mode-description', classes='setting-help'), network_ui.comparison()])
        if 'image-generation' in containers:
            def image_values():
                return {field.descriptor['key']:field.value() for field in self.fields
                        if field.descriptor['key'] in ('image_port', 'image_generation')}

            def update_image_model(model):
                field = next(field for field in self.fields if field.descriptor['key'] == 'image_model')
                field.query_one('#field-value', Input).value = model

            containers['image-generation'].compose_add_child(ImageDiscovery(image_values, update_image_model))
        if 'voice-output' in containers:
            def collect():
                return {field.descriptor['key']:field.value() for field in self.fields}

            def choose(key, value):
                field = next(field for field in self.fields if field.descriptor['key'] == 'voice_output_' + key)
                field.query_one('#field-value', Input).value = value

            containers['voice-output'].compose_add_child(OutputDiscovery(collect, choose))
        if row.get('action') and row['action'] != 'import-skills':
            label = ('Find skills' if row['action'] == 'discover-skills' else
                     'Add profile changes to review' if identifier == 'profile' else 'Add to review')
            children.append(Button(label, id='settings-section-action'))
        if identifier in ('models', 'approvals', 'connector:ssh'):
            label = {'approvals':'Reviewer model…',
                     'models':'Manage provider connections…',
                     'connector:ssh':'SSH key and repository token setup…'}[identifier]
            if identifier != 'approvals' or 'features' in self.model.base:
                button = Button(label, id='settings-dedicated')
                if identifier == 'models':
                    children.insert(1, button)
                else:
                    children.append(button)
        help_text = '\n\n'.join(value for value in (row.get('description'), row.get('help')) if value)
        if help_text or row.get('setup_command') or row.get('instructions') or row.get('setup_actions'):
            help_children = [Static(help_text, markup=False)] if help_text else []
            if row.get('setup_command'):
                help_children.append(Command(row['setup_command']))
            for action in row.get('setup_actions', []):
                help_children.extend([Label(action['label'], markup=False), Command(action['command'])])
            if row.get('instructions'):
                help_children.extend([Label('Instructions for the coding agent'), Static(row['instructions'], markup=False)])
            children.append(WrappingCollapsible(*help_children, title='More information', collapsed=True))
        children.extend(Feedback(error, classes='error') for error in row.get('errors', []))
        await target.mount(*children)
        if not live_ui_owner(self) or self._render_owner is not owner:
            return
        self._render_owner = None
        self.capture()
        self.navigation()

    def on_screen_resume(self):
        if self.model and live_ui_owner(self):
            self.refresh_saved()

    @work(exclusive=True, exit_on_error=False, group='settings-workspace-refresh')
    async def refresh_saved(self):
        if not live_ui_owner(self) or self._render_owner is not None:
            return
        section_revision = self._section_revision
        try:
            config = await asyncio.to_thread(self.app.service.config, self.sandbox_name)
            descriptors = await asyncio.to_thread(settings_controls.describe_host, config, self.app.state_root / self.sandbox_name)
            if (not live_ui_owner(self) or self._section_revision != section_revision
                    or self._render_owner is not None):
                return
            self.capture()
            if self.current == 'resources' and self.model.descriptors == descriptors:
                # Returning from a VM dialog must keep focus and the expanded draft.
                return
            self.model.refresh(descriptors)
            await self.show_section(self.current_section())
        except (OSError, ValueError) as error:
            if live_ui_owner(self) and self._section_revision == section_revision:
                self.query_one('#settings-message', Feedback).update(str(error))

    def current_section(self):
        identifiers = [row['id'] for row, _ in self.rows()]
        if self.current in identifiers:
            return self.current
        return 'skills' if (self.current or '').startswith('skills-candidates:') and 'skills' in identifiers else identifiers[0]

    @work(exit_on_error=False)
    async def review(self):
        self.capture()
        owner = self._review_owner = object()
        forms = self.model.forms()
        stamps = dict(self.model.stamps)
        self.navigation()
        try:
            plan = await asyncio.to_thread(settings_batch.prepare_forms, self.app.service, self.sandbox_name,
                                          forms, discovery=self.model.discovery)
            if (not active_ui_owner(self) or self._review_owner is not owner
                    or stamps != self.model.stamps):
                return
            self.app.push_screen(Review(self, plan))
        except (OSError, ValueError) as error:
            if live_ui_owner(self) and self._review_owner is owner:
                self.query_one('#settings-message', Feedback).update(str(error))
        finally:
            if self._review_owner is owner:
                self._review_owner = None
                if live_ui_owner(self):
                    self.navigation()

    def launch(self, review):
        if not live_ui_owner(self) or not active_ui_owner(review):
            return
        if self.app.active_job(self.sandbox_name) or self.app.upgrade_pending():
            review.query_one('#review-error', Feedback).update('Finish the current job or Factory upgrade before applying these settings.')
            return
        try:
            job = settings_jobs.start_job(self.app.state_root / self.sandbox_name, review.plan)
        except (OSError, ValueError) as error:
            review.query_one('#review-error', Feedback).update(str(error))
            return
        self.model.launched(job, review.plan)
        self.app.pop_screen()
        self.navigation()
        self.query_one('#settings-message', Feedback).update('Applying reviewed changes. You can keep editing; this job is also listed in Jobs.')
        # The app owns this monitor, independently of a Settings screen's lifetime.
        app, model, state = self.app, self.model, self.app.state_root / self.sandbox_name
        def monitor(log):
            while True:
                result = settings_jobs.job_status(state)
                if not result or result['id'] != job['id']:
                    result = settings_batch.read_result(state, job['id'])
                    if not result or result['status'] == 'running':
                        result = interrupted_result(job['id'], result)
                if result['status'] != 'running':
                    config = app.service.config(self.sandbox_name)
                    descriptors = settings_controls.describe_host(config, state)
                    def deliver():
                        views = [view for view in app.screen_stack if isinstance(view, SettingsWorkspace)
                                 and view.model is model and live_ui_owner(view)]
                        for view in views:
                            view.capture()
                        if model.reconcile(descriptors, result):
                            for view in views:
                                view._render_owner = object()
                                view.run_worker(view.show_section(view.current_section()))
                                view.navigation()
                    if app.is_running:
                        app.call_from_thread(deliver)
                    if result['status'] != 'succeeded':
                        raise ValueError(result.get('error') or 'Some settings were not applied. Reopen Settings to review completed and remaining changes.')
                    return result
                time.sleep(.25)
        app.start_task(self.sandbox_name, 'Apply settings changes · ' + self.sandbox_name, monitor,
                       success_message='All reviewed settings changes applied.')

    @work(exit_on_error=False)
    async def poll(self):
        if not live_ui_owner(self) or self._refreshing or not self.model:
            return
        self._refreshing = True
        try:
            self.capture()
            if self.model.submitted:
                identifier = self.model.submitted['job']
                state = self.app.state_root / self.sandbox_name
                result = await asyncio.to_thread(settings_jobs.job_status, state)
                if not result or result['id'] != identifier:
                    result = await asyncio.to_thread(settings_batch.read_result, state, identifier)
                    if not result or result['status'] == 'running':
                        result = interrupted_result(identifier, result)
                if not live_ui_owner(self):
                    return
                if result and result['status'] != 'running':
                    config = await asyncio.to_thread(self.app.service.config, self.sandbox_name)
                    descriptors = await asyncio.to_thread(settings_controls.describe_host, config, state)
                    if not live_ui_owner(self):
                        return
                    self.capture()
                    if self.model.reconcile(descriptors, result):
                        await self.show_section(self.current_section())
            if self.model.result:
                statuses = {'running':'Applying changes', 'succeeded':'All reviewed settings changes applied',
                            'failed':'Some changes were not applied', 'interrupted':'The update was interrupted'}
                result = self.model.result
                text = statuses.get(result['status'], result['status'])
                text += ''.join('\n' + step['label'] + ': ' + step['status'] for step in result.get('steps', []))
                if result.get('error'):
                    text += '\n' + result['error']
                if self.model.warning:
                    text += '\n' + self.model.warning
                self.query_one('#settings-message', Feedback).update(text)
            self.navigation()
        except (OSError, ValueError) as error:
            if live_ui_owner(self):
                self.query_one('#settings-message', Feedback).update(str(error))
        finally:
            self._refreshing = False

    @work(exit_on_error=False)
    async def section_action(self):
        self.capture()
        identifier = self.current
        row = next(row for row, _ in self.rows() if row['id'] == identifier)
        values = {**self.model.values(identifier), **{field.descriptor['key']:field.value() for field in self.fields}}
        if row['action'] != 'discover-skills':
            self.model.change(identifier, values, stage=True)
            self.navigation()
            self.query_one('#settings-message', Feedback).update(row['label'] + ' staged. Review changes to apply it with your other edits.')
            return
        owner = self._discover_owner = object()
        self.navigation()
        try:
            found = await asyncio.to_thread(browser_features.discover_skills, values['source'], values['ref'])
            if not active_ui_owner(self) or self._discover_owner is not owner or self.current != identifier:
                return
            descriptor = dict(id='skills-candidates:' + secrets.token_hex(16), label='Choose skills to add',
                fields=[{**browser_features.field('selected', 'Skills', 'multi', []),
                         'choices':[(item['name'] + ' · ' + item['folder'], item['id']) for item in found if not item.get('error')]}],
                errors=[item['name'] + ': ' + item['error'] for item in found if item.get('error')])
            parent = next(item for item in self.model.descriptors if item['id'] == 'skills')
            for child in parent['children'][:]:
                if child['id'].startswith('skills-candidates:'):
                    parent['children'].remove(child)
                    self.model.discard(child['id'])
            parent['children'].append(descriptor)
            self.model.base[descriptor['id']] = settings_draft.defaults(descriptor)
            self.model.discovery = dict(source=values['source'].strip(), ref=values['ref'].strip(), rows=found, descriptor=descriptor)
            self.navigation()
            await self.show_section(descriptor['id'])
        except (OSError, ValueError) as error:
            if live_ui_owner(self) and self._discover_owner is owner:
                self.query_one('#settings-message', Feedback).update(str(error))
        finally:
            if self._discover_owner is owner:
                self._discover_owner = None
                if live_ui_owner(self):
                    self.navigation()

    @on(Button.Pressed)
    async def pressed(self, event):
        if not live_event_control(self, event.button) or not active_ui_owner(self) or event.button.disabled:
            return
        event.stop()
        if event.button.id == 'settings-close':
            self.action_back()
        elif event.button.id == 'settings-discard':
            self.model.discard(self.current)
            if self.current == 'resources':
                self.scratch_actions.clear()
            await self.show_section(self.current)
        elif event.button.id == 'settings-review' and not event.button.disabled:
            self.review()
        elif event.button.id == 'settings-section-action':
            self.section_action()
        elif event.button.id == 'settings-dedicated':
            self.capture()
            try:
                config = await asyncio.to_thread(self.app.service.config, self.sandbox_name)
            except (OSError, ValueError) as error:
                if live_ui_owner(self):
                    self.query_one('#settings-message', Feedback).update(str(error))
                return
            if not active_ui_owner(self):
                return
            record = {'name':self.sandbox_name, 'config':config, 'engine':config['engine'],
                      'workspace':config['workspace']}
            if self.current == 'resources':
                from .sandbox_tui import SettingsForm
                self.app.push_screen(SettingsForm(self.app.configuration_draft(record), editing=True, setting='resources'))
            elif self.current in ('models', 'approvals'):
                self.app.perform('models', record=record)
            else:
                from .sandbox_tui import SSHScreen
                self.app.push_screen(SSHScreen(record))

    def action_back(self):
        self.capture()
        self.app.pop_screen()
