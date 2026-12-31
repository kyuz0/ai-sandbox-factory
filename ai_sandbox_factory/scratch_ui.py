"""Optional scratch VM permissions and explicit owner actions."""
import asyncio
import subprocess

from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Button, DataTable, Input, Label, Select, Static

from . import host_platform, scratch, scratch_policy
from .scratch_policy import ACTIONS, dimensions
from .tui_widgets import (Bullet, Checkbox, ChoiceDialog, Command, Details, Feedback,
                          WrappingCollapsible, active_ui_owner, live_event_control, live_ui_owner)


LIMITS = {'cpus': 'vCPUs', 'memory_gib': 'RAM (GiB)', 'disk_gib': 'Disk (GiB)'}
EDITORS = {'actions': 'Choose actions', 'limits': 'VM limits', 'network': 'Network'}


def show_vm_controls(state):
    try:
        return scratch.present(state)
    except (OSError, ValueError):
        # Keep status and recovery reachable when the local record is unreadable.
        return True


def delegation(policy):
    if not policy['enabled']:
        return 'Off'
    allowed = policy['allow']
    if not allowed:
        return 'Ask except for network changes' if policy['auto_network'] else 'Ask each time'
    if set(allowed) == set(ACTIONS):
        return 'All five actions allowed'
    return 'Allow ' + ', '.join(action.capitalize() for action in allowed)


def network(policy):
    web = 'Internet follows sandbox rules' if policy['internet'] else 'Internet off'
    return web + ' · ' + workspace_access(policy) if policy['ports'] else web


def workspace_access(policy):
    ports = ', '.join(map(str, policy['ports']))
    return 'The VM can connect to sandbox ports ' + ports


class ActionChoice(Checkbox):
    BINDINGS = [('left', 'ask', 'Ask first'), ('right', 'allow', 'Allow')]

    def action_ask(self):
        self.value = False

    def action_allow(self):
        self.value = True


class ReviewError(Feedback, can_focus=True):
    """Keep the plan diagnostic reachable above the action bar."""


class ScratchEditor(ChoiceDialog[dict]):
    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, editor, policy, on_choice, *, approved=None):
        super().__init__(on_choice=on_choice)
        self.editor, self.policy = editor, policy
        self.approved = approved

    def compose(self):
        with Vertical(id='confirm-box'):
            titles = {**EDITORS, 'resize': 'Resize VM', 'connections': 'Current connections'}
            yield Label('Scratch VM · ' + titles[self.editor])
            with VerticalScroll(classes='scratch-body form spaced-form-fields'):
                if self.editor == 'actions':
                    with Horizontal(classes='setting'):
                        yield Button('Allow all', id='scratch-all')
                        yield Button('Ask for all', id='scratch-none')
                    for action in ACTIONS:
                        allowed = action in self.policy['allow']
                        with Horizontal(classes='scratch-action-row'):
                            yield ActionChoice(action.capitalize(), value=allowed, name=action, id='grant-' + action)
                            yield Static('Allow' if allowed else 'Ask first', classes='scratch-verdict')
                    yield Static('Reset and delete erase all files in the VM.', classes='setting-help')
                elif self.editor in ('limits', 'resize'):
                    for key, label in LIMITS.items():
                        with Vertical(classes='setting'):
                            yield Label(label)
                            yield Input(str(self.policy[key]), id=key, type='integer')
                else:
                    if self.approved:
                        yield Details([('Approved', network(self.approved))])
                    with Vertical(classes='setting'):
                        yield Label('Internet access')
                        yield Select([('Use sandbox web rules', True), ('Off', False)],
                                     value=self.policy['internet'], allow_blank=False, id='internet')
                    if not self.approved or self.approved['ports']:
                        with Vertical(classes='setting'):
                            yield Label('Sandbox ports the VM can reach')
                            yield Input(', '.join(map(str, self.policy['ports'])), id='ports', placeholder='e.g. 3000, 5432')
                    if self.editor == 'network':
                        with Vertical(classes='setting'):
                            yield Label('When the agent changes VM connections')
                            yield Select([('Ask first', False), ('Allow within these limits', True)],
                                         value=self.policy['auto_network'], allow_blank=False, id='auto-network')
            yield Feedback('', id='scratch-error', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='scratch-cancel')
                yield Button('Done', id='scratch-done', variant='primary')

    def on_mount(self):
        first = {'limits': '#cpus', 'resize': '#cpus', 'actions': '#grant-create'}
        self.query_one(first.get(self.editor, '#internet')).focus()

    def action_cancel(self):
        self.dismiss()

    @on(Checkbox.Changed)
    def changed(self, event):
        if live_event_control(self, event.checkbox):
            event.checkbox.parent.query_one('.scratch-verdict', Static).update('Allow' if event.value else 'Ask first')

    @on(Input.Submitted)
    def submitted(self):
        self.save()

    @on(Button.Pressed)
    def pressed(self, event):
        if not active_ui_owner(self) or not live_event_control(self, event.button):
            return
        action = event.button.id
        if action in ('scratch-all', 'scratch-none'):
            for box in self.query(ActionChoice):
                box.value = action == 'scratch-all'
        elif action == 'scratch-done':
            self.save()
        else:
            self.dismiss()

    def save(self):
        value = self.policy.copy()
        focus = '#grant-create'
        try:
            if self.editor == 'actions':
                value['allow'] = [box.name for box in self.query(ActionChoice) if box.value]
            elif self.editor in ('limits', 'resize'):
                for key, label in LIMITS.items():
                    focus = '#' + key
                    raw = self.query_one(focus, Input).value.strip()
                    minimum = scratch_policy.SCRATCH_MINIMUM[key]
                    if not raw.isdecimal() or len(raw) > 9 or int(raw) < minimum:
                        raise ValueError(f'Enter a whole number of at least {minimum} for {label}.')
                    value[key] = int(raw)
                if self.editor == 'resize' and value['disk_gib'] < self.approved['disk_gib']:
                    raise ValueError('The VM disk can grow but cannot shrink.')
            else:
                focus = '#ports'
                raw = self.query_one(focus, Input).value.strip() if self.query(focus) else ''
                entries = [item.strip() for item in raw.split(',')] if raw else []
                if any(not item.isdecimal() or len(item) > 5 for item in entries):
                    raise ValueError('Enter TCP ports from 1024 to 65535 separated by commas.')
                value.update(internet=self.query_one('#internet', Select).value, ports=list(map(int, entries)))
                if self.editor == 'network':
                    value['auto_network'] = self.query_one('#auto-network', Select).value
                elif value['internet'] and not self.approved['internet']:
                    focus = '#internet'
                    raise ValueError('Enable internet access in Scratch VM settings first.')
                elif set(value['ports']) - set(self.approved['ports']):
                    raise ValueError('Choose an approved port or change the allowed ports in Scratch VM settings first.')
            value = scratch.normalize(value)
        except ValueError as error:
            self.add_class('invalid-entry')
            self.query_one(Feedback).update(str(error))
            field = self.query_one(focus)
            field.focus()
            self.call_after_refresh(field.scroll_visible, animate=False)
            return
        self.dismiss(value)


class ScratchFields(Vertical):
    """Draft-only until the enclosing creation or settings review is applied."""
    DEFAULT_CSS = '''
    ScratchFields { height: auto; }
    ScratchFields .scratch-option { height: auto; margin: 0 0 1 0; }
    ScratchFields .scratch-option Button { width: 20; min-width: 20; }
    ScratchFields .scratch-option Static { width: 1fr; height: auto; }
    '''

    class Changed(Message):
        def __init__(self, control):
            self._control = control
            super().__init__()

        @property
        def control(self):
            return self._control

    def __init__(self, config, *, name=None, value=None, remembered=None, provisioned=False):
        super().__init__()
        self.initial = scratch.policy(config)
        self.policy = value or self.initial
        self.sandbox_name = name
        self.provisioned = provisioned
        self.remembered = remembered if remembered is not None else []
        if self.policy['allow']:
            self.remembered[:] = self.policy['allow']

    def compose(self):
        with WrappingCollapsible(title='Scratch VM · ' + delegation(self.policy),
                                 collapsed=self.policy == self.initial, id='scratch-vm'):
            if hint := host_platform.scratch_setup_hint():
                yield Static(hint, classes='setting-help', markup=False)
            if self.provisioned:
                yield Static('Delete the VM before turning off Scratch.', classes='setting-help')
            yield Checkbox('Enable Scratch VM', id='scratch-enabled', value=self.policy['enabled'],
                           disabled=self.provisioned)
            with Vertical(classes='setting scratch-delegation'):
                yield Checkbox('Let the agent act without asking', value=bool(self.policy['allow']), id='scratch-allow')
                yield Static('Reset and delete erase the VM disk.', classes='setting-help')
            for key, label in EDITORS.items():
                with Horizontal(classes='scratch-option'):
                    yield Button(label + '…', id='scratch-' + key, name=key,
                                 disabled=self.provisioned and key == 'limits')
                    yield Static(self.description(key), markup=False, id='scratch-summary-' + key)
            if self.sandbox_name:
                yield Button('VM status and actions…' if self.provisioned else 'Create or manage VM…',
                             id='scratch-manage', disabled=self.policy != self.initial)
                yield Static(self.manage_help(), id='scratch-saved', classes='setting-help')

    def on_mount(self):
        self.show_options()

    def show_options(self):
        for control in self.query('.scratch-delegation, .scratch-option, #scratch-manage, #scratch-saved'):
            control.display = self.policy['enabled']

    @on(Checkbox.Changed, '#scratch-enabled')
    def enable(self, event):
        event.stop()
        if live_event_control(self, event.checkbox):
            self.update_policy({**self.policy, 'enabled': event.value})

    def manage_help(self):
        if self.policy != self.initial:
            return 'Save these changes before managing the VM.'
        return 'Stop the VM to resize it.' if self.provisioned else ''

    def description(self, key):
        if key == 'network':
            return network(self.policy) + (' · Changes within limits' if self.policy['auto_network'] else '')
        return (delegation if key == 'actions' else dimensions)(self.policy)

    def update_policy(self, policy):
        if not live_ui_owner(self):
            return
        self.policy = policy
        enabled = self.query_one('#scratch-enabled', Checkbox)
        with enabled.prevent(Checkbox.Changed):
            enabled.value = policy['enabled']
        self.show_options()
        if policy['allow']:
            self.remembered[:] = policy['allow']
        control = self.query_one('#scratch-allow', Checkbox)
        with control.prevent(Checkbox.Changed):
            control.value = bool(policy['allow'])
        self.query_one('#scratch-vm', WrappingCollapsible).title = 'Scratch VM · ' + delegation(policy)
        for key in EDITORS:
            self.query_one('#scratch-summary-' + key, Static).update(self.description(key))
        if self.sandbox_name:
            self.query_one('#scratch-manage').disabled = self.policy != self.initial
            self.query_one('#scratch-saved', Static).update(self.manage_help())
        self.post_message(self.Changed(self))

    @on(Checkbox.Changed, '#scratch-allow')
    def toggle(self, event):
        event.stop()
        if live_event_control(self, event.checkbox):
            allowed = list(self.remembered or ACTIONS) if event.value else []
            self.update_policy({**self.policy, 'allow': allowed})

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if not active_ui_owner(self) or not live_event_control(self, event.button) or event.button.disabled:
            return
        if event.button.id == 'scratch-manage':
            self.app.push_screen(ScratchManager(self.sandbox_name))
        else:
            self.app.push_screen(ScratchEditor(event.button.name, self.policy, self.update_policy))


class ScratchManager(ChoiceDialog):
    """Read state on demand and submit exactly the plan the owner reviewed."""
    BINDINGS = [('escape', 'cancel', 'Close')]

    def __init__(self, name, *, drafts=None):
        super().__init__()
        self.sandbox_name = name
        self.drafts = drafts or {}
        self.checking = False
        self.plan = None

    def compose(self):
        with Vertical(id='confirm-box'):
            yield Label('Scratch VM · ' + self.sandbox_name, markup=False)
            with VerticalScroll(classes='scratch-body'):
                yield Static('Checking the VM…')
            with Horizontal(classes='dialog-actions'):
                yield Button('Close', id='scratch-close')
                yield Button('Refresh', id='scratch-refresh')
                yield Button('Apply', id='scratch-apply')

    def on_mount(self):
        self.state_path = self.app.state_root / self.sandbox_name
        self.check()

    def action_cancel(self):
        if self.plan:
            self.check()
        else:
            self.dismiss()

    def check(self, action=None, **params):
        if self.checking:
            return
        if action in ('resize', 'network'):
            self.drafts[action] = params
        self.checking = True
        self.plan = None
        self.query_one('#scratch-apply').display = False
        self.query_one('#scratch-refresh').disabled = True
        self.query_one('#scratch-close', Button).label = 'Close'
        self.query_one('#scratch-close').focus()
        self.load(action, params)

    @work(exit_on_error=False)
    async def load(self, action, params):
        body = self.query_one(VerticalScroll)
        await body.remove_children()
        if not live_ui_owner(self):
            return
        await body.mount(Static('Checking the VM…'))
        try:
            if action:
                plan = await asyncio.to_thread(scratch.plan, self.state_path, action,
                                               revision=self.status['revision'], **params)
                children = [Bullet(line) for line in plan['summary']]
            else:
                plan = None
                self.status = await asyncio.to_thread(scratch.status, self.state_path)
                children = list(self.status_view(self.status))
        except (OSError, ValueError, RuntimeError) as error:
            plan = None
            children = [ReviewError(str(error), markup=False)]
        if not live_ui_owner(self):
            return
        await body.remove_children()
        if not live_ui_owner(self):
            return
        await body.mount(*children)
        if not live_ui_owner(self):
            return
        self.checking = False
        self.plan = plan
        self.query_one('#scratch-refresh').disabled = False
        self.query_one('#scratch-refresh').display = not plan
        if isinstance(children[0], ReviewError):
            children[0].focus()
        if plan:
            self.query_one('#scratch-close', Button).label = 'Cancel'
            apply = self.query_one('#scratch-apply', Button)
            apply.label = 'Apply connections' if action == 'network' else action.capitalize() + ' VM'
            apply.variant = 'error' if action in ('reset', 'delete') else 'primary'
            apply.display = True
        body.scroll_home(animate=False)

    def status_view(self, status):
        state, policy = status['state'], status['policy']
        facts = [('VM', 'Not created' if state == 'absent' else state.capitalize()),
                 ('Size', dimensions(status['size'])), ('Connections', network(status)),
                 ('Agent requests', delegation(policy))]
        yield Details(facts)
        if state == 'running' and (policy['allow'] or policy['auto_network']) and not status['dispatcher']:
            yield Feedback('Automatic approvals are unavailable. Check Requests.', markup=False)
        if status.get('error'):
            yield Feedback(status['error'], markup=False)
        if status['ready']:
            yield Button('SSH shell', id='scratch-ssh')
            yield Label('From the sandbox', classes='command-label')
            yield Command('ssh scratch')
        action = {'absent': 'create', 'stopped': 'start', 'running': 'stop', 'uncertain': 'recover'}.get(state)
        if action:
            with_actions = [Button(action.capitalize() + ' VM…', name=action, id='scratch-' + action)]
            if state == 'stopped':
                with_actions.append(Button('Resize VM…', id='scratch-resize'))
            if state != 'uncertain' and (policy['internet'] or policy['ports']):
                with_actions.append(Button('Connections…', id='scratch-connections'))
            yield Horizontal(*with_actions, classes='scratch-controls')
        if state in ('running', 'stopped'):
            yield Horizontal(Button('Reset VM…', name='reset', id='scratch-reset'),
                             Button('Delete VM…', name='delete', id='scratch-delete'), classes='scratch-danger')

    @on(Button.Pressed)
    def pressed(self, event):
        if not active_ui_owner(self) or not live_event_control(self, event.button) or event.button.disabled:
            return
        action = event.button.id
        if action == 'scratch-close':
            self.action_cancel()
        elif action == 'scratch-ssh':
            try:
                with self.app.suspend():
                    scratch.ssh(self.state_path)
            except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
                self.notify(str(error), severity='error')
            self.check()
        elif action == 'scratch-refresh':
            self.check()
        elif action == 'scratch-apply' and self.plan:
            plan, state, name, app = self.plan, self.state_path, self.sandbox_name, self.app
            drafts = self.drafts
            self.plan = None
            self.dismiss()
            title = plan['action'].capitalize() + ' scratch VM'
            app.start_task(name, title + ' · ' + name, lambda log: scratch.apply(state, plan),
                           working=title, success_message=lambda result: 'Scratch VM · ' + result['state'],
                           on_failure=lambda error: app.push_screen(ScratchManager(name, drafts=drafts)),
                           failure_label='Check VM')
        elif action == 'scratch-resize':
            self.app.push_screen(ScratchEditor('resize', self.drafts.get('resize', self.status['size']),
                lambda value: self.check('resize', **scratch_policy.shape(value)), approved=self.status['size']))
        elif action == 'scratch-connections':
            initial = {key: self.status[key] for key in ('internet', 'ports')}
            self.app.push_screen(ScratchEditor('connections', self.drafts.get('network', initial),
                lambda value: self.check('network', internet=value['internet'], ports=value['ports']),
                approved=self.status['policy']))
        elif not self.plan and event.button.name in (*ACTIONS, 'recover'):
            self.check(event.button.name)


class ScratchInventory(ChoiceDialog[str]):
    """Inspect guests only while the owner is looking at the VM list."""
    BINDINGS = [('escape', 'cancel', 'Close')]
    DEFAULT_CSS = """
    ScratchInventory #confirm-box { height: 90%; width: 96; }
    ScratchInventory DataTable { height: 1fr; margin-top: 1; }
    ScratchInventory Input { margin-top: 1; }
    """

    def compose(self):
        with Vertical(id='confirm-box'):
            yield Label('Scratch VMs', classes='title')
            yield Input(placeholder='Find a parent sandbox', compact=True, id='vm-filter')
            yield DataTable(cursor_type='row', zebra_stripes=True)
            yield Static('Checking VMs…', id='vm-count', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Close', id='vm-close')
                yield Button('Refresh', id='vm-refresh')
                yield Button('Manage…', id='vm-manage', disabled=True, variant='primary')

    def on_mount(self):
        self.rows = []
        self.query_one(DataTable).add_columns('Sandbox', 'Status', 'CPU', 'RAM', 'Disk', 'Web')
        self.query_one('#vm-filter').focus()
        self.load()

    @work(exit_on_error=False)
    async def load(self):
        button = self.query_one('#vm-refresh')
        button.disabled = True
        try:
            self.rows = await asyncio.to_thread(scratch.inventory, self.app.state_root)
            if live_ui_owner(self):
                self.filter_rows()
        except (OSError, ValueError) as error:
            self.query_one('#vm-count', Static).update(str(error))
        finally:
            button.disabled = False

    @on(Input.Changed)
    def filter_rows(self):
        if not self.is_mounted:
            return
        table = self.query_one(DataTable)
        table.clear()
        text = self.query_one(Input).value.casefold()
        for row in self.rows:
            if text not in row['name'].casefold():
                continue
            size = row.get('size', {})
            table.add_row(row['name'], row['state'].capitalize(), str(size.get('cpus', '–')),
                          *(f'{size[k]}G' if k in size else '–' for k in ('memory_gib', 'disk_gib')),
                          '–' if 'internet' not in row else 'On' if row['internet'] else 'Off', key=row['name'])
        message = ('No matching VMs.' if self.rows else 'No VMs yet. Open Settings → Resources & environment → Scratch VM.')
        if table.row_count:
            message = f'{table.row_count} of {len(self.rows)} VMs' if text else f'{len(self.rows)} VM' + ('s' if len(self.rows) != 1 else '')
        self.query_one('#vm-count', Static).update(message)
        self.query_one('#vm-manage').disabled = not table.row_count

    def action_cancel(self):
        self.dismiss()

    @on(DataTable.RowSelected)
    @on(Button.Pressed, '#vm-manage')
    def manage(self):
        table = self.query_one(DataTable)
        if table.row_count and active_ui_owner(self):
            self.dismiss(table.get_row_at(table.cursor_row)[0])

    @on(Button.Pressed, '#vm-close')
    def close_list(self):
        self.action_cancel()

    @on(Button.Pressed, '#vm-refresh')
    def reload_list(self):
        self.load()
