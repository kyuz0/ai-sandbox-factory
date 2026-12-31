"""Guided New sandbox. Expert and Simple share one mounted SettingsForm."""
import asyncio

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Collapsible, Input, Label, Select, Static, TextArea

from . import network_ui, settings_catalog, creation_workspace, hosted_models, local_chat, network_groups, primary_workspace, sandbox, simple_setup
from .credentials_ui import LocalKeysDialog
from .models_ui import HostedProviders, ProviderDialog
from .settings_controls import NATIVE_APPROVAL_LABELS
from .scratch_ui import ScratchFields, delegation, dimensions, workspace_access
from .tui_widgets import WrappingCollapsible
from .tui_widgets import Checkbox, Details, EntryDialog, Feedback, active_ui_owner, live_event_control


class SavedSetup(EntryDialog):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = '''
    SavedSetup { align: center middle; }
    #saved-dialog { width: 70; max-width: 94%; height: auto; padding: 1 2; background: #34383d; border: solid #f2b544; }
    '''

    def __init__(self, setups):
        super().__init__()
        self.setups = setups

    def compose(self):
        with Vertical(id='saved-dialog'):
            yield Label('Use a saved setup', classes='title')
            with Vertical(classes='setting'):
                yield Label('Sandbox')
                yield Select([(Text(row['name'] + ' · ' + primary_workspace.AGENTS[row['agent']]), i)
                              for i, row in enumerate(self.setups)], value=0, allow_blank=False, id='saved-choice')
            yield Details([], id='saved-values')
            yield Static('Check the model again. No folders, keys, search or extra permissions are copied.',
                         classes='setting-help')
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='saved-cancel')
                yield Button('Use setup', variant='primary', id='saved-use')

    @on(Select.Changed)
    def preview(self):
        row = self.setups[self.query_one(Select).value]
        label = next(p['label'] for p in simple_setup.presets() if p['id'] == row['preset'])
        self.query_one(Details).set_rows([('Ports to check', row['ports'] or 'None'), ('Web access', label),
                                          ('Approvals', row['approval'])])

    @on(Button.Pressed)
    def pressed(self, event):
        self.dismiss(self.setups[self.query_one(Select).value] if event.button.id == 'saved-use' else None)

    def action_cancel(self):
        self.dismiss()


class AllowedSites(EntryDialog):
    """Only read the selected local list, on demand."""
    BINDINGS = [('escape', 'close', 'Close')]
    DEFAULT_CSS = '''
    AllowedSites { align: center middle; }
    #sites-dialog { width: 76; max-width: 94%; height: 94%; padding: 1 2; background: #34383d; border: solid #f2b544; }
    #site-results { height: 1fr; min-height: 2; background: #24292f; padding: 0 1; }
    #site-buttons { height: 1; margin-top: 1; }
    #site-buttons Button { min-width: 12; margin-right: 1; }
    '''

    def __init__(self, groups):
        super().__init__()
        self.groups = groups
        self.page = 1

    def compose(self):
        with Vertical(id='sites-dialog'):
            yield Label('Included websites', classes='title')
            yield Select([(Text(network_groups.catalog()[g]['title']), g) for g in self.groups],
                         value=self.groups[0], allow_blank=False, id='site-group')
            with Horizontal(classes='path-row'):
                yield Input(placeholder='Filter by domain', id='site-query')
                yield Button('Search', id='site-search')
            yield Static('', id='site-count', markup=False)
            with VerticalScroll(id='site-results'):
                yield Static('', id='site-list', markup=False)
            yield Static('A leading dot includes subdomains. Lists may refresh at creation.', classes='setting-help')
            with Horizontal(id='site-buttons'):
                yield Button('Previous', id='site-previous')
                yield Button('Next', id='site-next')
                yield Static('', classes='action-spacer')
                yield Button('Close', id='site-close', variant='primary')

    def action_close(self):
        self.dismiss()

    @on(Select.Changed, '#site-group')
    @on(Input.Submitted, '#site-query')
    def search(self):
        self.fetch(1)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'site-close':
            self.action_close()
        elif event.button.id == 'site-search':
            self.search()
        else:
            self.fetch(self.page + (1 if event.button.id == 'site-next' else -1))

    @work(exclusive=True, group='sites')
    async def fetch(self, page):
        query = self.query_one('#site-query', Input).value.strip()
        group = self.query_one('#site-group', Select).value
        body = {'group': group, 'query': query, 'page': page}
        count = self.query_one('#site-count', Static)
        previous, following = self.query_one('#site-previous'), self.query_one('#site-next')
        previous.disabled = following.disabled = True
        count.update('Reading local list…')
        self.query_one('#site-list', Static).update('')
        try:
            result = await asyncio.to_thread(simple_setup.sites, body)
        except (ValueError, OSError) as exc:
            if active_ui_owner(self):
                count.update(str(exc))
            return
        if active_ui_owner(self):
            self.page = result['page']
            previous.disabled = self.page == 1
            following.disabled = self.page >= result['pages']
            count.update(f"{result['total']:,} domains · Page {self.page} of {result['pages']}" if result['total']
                         else 'No matching websites. Try another domain.')
            self.query_one('#site-list', Static).update('\n'.join(result['domains']))
            self.query_one('#site-results', VerticalScroll).scroll_home(animate=False)


class GuidedSetup(Vertical):
    DEFAULT_CSS = '''
    GuidedSetup, GuidedSetup Vertical { height: auto; }
    GuidedSetup Horizontal { height: 1; }
    GuidedSetup Horizontal > Button { margin: 0 1 0 0; min-width: 12; padding: 0 2; }
    GuidedSetup .setting-help { margin-top: 1; }
    GuidedSetup #guided-port-row { margin-top: 1; }
    #guided-ports { width: 24; }
    #guided-source, #guided-approval { max-width: 40; }
    #guided-groups { margin-top: 1; }
    #guided-filter { max-width: 32; }
    #guided-model-result { margin: 1 0 0 0; }
    #guided-summary { margin: 0 0 1 0; }
    #guided-access-help { margin-bottom: 1; }
    #guided-vm { margin-top: 1; height: auto; }
    GuidedSetup Button:focus { text-style: bold underline; }
    '''

    def __init__(self, workspace):
        super().__init__()
        self.workspace_step = workspace
        self.step = 'model'
        self.resuming = self.editing_row = False
        self.models = []
        self.selected = None
        self.request = self.hosted = None
        self.last_source = None
        self.extra_hosts = False
        self.mode = 'allowlist'
        self.custom_sites = False
        self.expert_display = {}
        self.reviewed = None
        self.display = False

    @property
    def simple(self):
        return self.workspace_step.simple

    @property
    def agent(self):
        return self.screen.primary

    @property
    def model_title(self):
        return 'Sign-in' if self.screen.native else 'Model'

    def compose(self):
        with Vertical(id='guided-model'):
            if not self.screen.native:
                with Vertical(classes='setting'):
                    yield Label('Model source')
                    yield Select([('Local server', 'local'), ('Hosted API', 'hosted'), ('Installed plugin', 'plugin')],
                                 value='local', allow_blank=False, id='guided-source')
                with Vertical(id='guided-local'):
                    with Vertical(classes='setting'):
                        yield Label('Local model ports')
                        with Horizontal(id='guided-port-row'):
                            yield Input(placeholder='e.g. 8000,8080', id='guided-ports')
                            yield Button('Find models', id='guided-find')
                        yield Static('Check only these ports on this computer.', markup=False,
                                     id='guided-status', classes='setting-help')
                    with Vertical(id='guided-results', classes='setting'):
                        yield Input(placeholder='Filter by name or model ID', id='guided-filter')
                        yield Select([], prompt='Choose a chat model', id='guided-model-result')
                        yield Static('', id='guided-current', markup=False, classes='setting-help')
                        yield Button('Server key…', id='guided-key')
                    yield Feedback('', id='guided-problems', markup=False)
                with Vertical(id='guided-hosted'):
                    yield Static('Prompts and relevant file content can go to the provider. Usage may cost money.',
                                 classes='setting')
                    yield Button('Connect hosted provider…', id='guided-connect')
                    yield Static('Choose a model after the sandbox starts.', classes='setting-help')
                with Vertical(id='guided-plugin'):
                    yield Static('Use one provider. Check its destinations before sending prompts or files.',
                                 id='guided-plugin-help', classes='setting-help')
            else:
                yield Static('Sign in when you first open the sandbox. The agent uses its own model selection.',
                             classes='setting')
        with Vertical(id='guided-permissions'):
            with Vertical(classes='setting'):
                yield Label('Website access')
                yield Checkbox('All public websites', id='guided-public')
                with Horizontal(id='guided-groups'):
                    for row in simple_setup.presets():
                        if row['id'] in ('news', 'developer'):
                            yield Checkbox(row['label'], id='guided-' + row['id'])
                yield Static('', id='guided-access-help', classes='setting-help')
                with Horizontal(id='guided-access-actions'):
                    yield Button('View sites…', id='guided-sites')
                    yield Button('Allow unrestricted access…', id='guided-unrestricted')
                yield network_ui.comparison()
            with Vertical(classes='setting'):
                if self.agent == 'opencode':
                    yield Static('OpenCode controls search within these network rules.', classes='setting-help')
                else:
                    yield Checkbox('Web search', id='guided-search')
                    yield Static('', classes='setting-help', id='guided-search-help', markup=False)
            with Vertical(classes='setting'):
                if self.agent in ('opencode', 'hermes'):
                    yield Static('Hermes controls tools inside the sandbox.' if self.agent == 'hermes' else
                                 'OpenCode asks before shell commands, external folders and build edits.',
                                 classes='setting-help')
                else:
                    yield Label('Approvals')
                    choices = ([('Auto · Reviewer decides', 'automatic'), ('Auto · Ask when needed', 'assisted'),
                                ('Manual · Ask me', 'manual')] if self.agent == 'pi' else
                               [(NATIVE_APPROVAL_LABELS[self.agent], 'automatic'), ('Ask for approval', 'manual')])
                    yield Select(choices, value='automatic', allow_blank=False, id='guided-approval')
            vm = simple_setup.scratch_choices()
            with WrappingCollapsible(title='Scratch VM · Off', id='guided-vm'):
                yield Static('Root access inside a Linux VM with Docker and Compose. Starts only on request. '
                             'Project files stay separate.',
                             classes='setting-help')
                if vm['hint']:
                    yield Static(vm['hint'], classes='setting-help')
                yield Checkbox('Enable Scratch VM', id='guided-vm-enabled')
                yield Checkbox('Allow create, start and stop without asking', id='guided-vm-auto')
                yield Static('', id='guided-vm-help', classes='setting-help')
                yield Checkbox('Let the VM use the sandbox’s web access', id='guided-vm-web')
                yield Static('', id='guided-vm-limits', classes='setting-help')
        with Vertical(id='guided-review'):
            yield Details([], id='guided-summary')
            with Horizontal():
                yield Button('Edit workspace', id='edit-workspace')
                yield Button('Edit ' + self.model_title.lower(), id='edit-model')
                yield Button('Edit access', id='edit-access')

    def activate(self):
        if not active_ui_owner(self):
            return
        if not self.expert_display:
            body = self.screen.query_one('.form', VerticalScroll)
            self.expert_display = {child: child.display for child in body.children
                                   if child is not self and child.id != 'form-error'}
            if not self.screen.native:
                saved = self.workspace_step.saved_setup
                self.query_one('#guided-ports', Input).value = (saved or {}).get('ports', '')
                self.query_one('#guided-results').display = False
        if not self.simple:
            self.show_step('expert')
            return
        if self.editing_row:
            self.show_step('model')
            self.advance()
        else:
            try:
                self.read_expert()
                self.show_step('model')
            except ValueError as error:
                self.show_step('expert')
                self.screen.query_one('#form-error', Feedback).update(str(error))

    def select(self, field):
        return self.screen.query_one('#' + field, Select)

    @property
    def source(self):
        return None if self.screen.native else self.select('guided-source').value

    def switch(self):
        if self.simple:
            self.sync(strict=False)
            self.show_step('expert')
        else:
            self.read_expert()
            # Recompile Review from the active controls after any Expert edits.
            if self.step == 'review':
                self.editing_row = True
                self.show_step('model')
                self.advance()
            else:
                self.show_step(self.step)

    def read_vm(self):
        vm = self.screen.query_one(ScratchFields).policy
        custom = bool(vm['allow']) and vm['allow'] != simple_setup.VM_ACTIONS
        auto = self.query_one('#guided-vm-auto', Checkbox)
        web = self.query_one('#guided-vm-web', Checkbox)
        enable = self.query_one('#guided-vm-enabled', Checkbox)
        with enable.prevent(Checkbox.Changed):
            enable.value = vm['enabled']
        auto.display = vm['enabled'] and not custom
        web.display = vm['enabled']
        for selector in ('#guided-vm-help', '#guided-vm-limits'):
            self.query_one(selector).display = vm['enabled']
        with auto.prevent(Checkbox.Changed), web.prevent(Checkbox.Changed):
            auto.value = bool(vm['allow'])
            web.value = vm['internet']
        help_text = 'Reset and delete still need your approval.'
        if custom:
            help_text = delegation(vm) + '. Change actions in Expert.'
            if {'reset', 'delete'}.intersection(vm['allow']):
                help_text += ' The agent can erase VM files without asking.'
        self.query_one('#guided-vm-help', Static).update(help_text)
        limits = dimensions(vm) + (' · ' + workspace_access(vm) if vm['ports'] else '')
        if vm['enabled'] and vm['auto_network']:
            limits += ' · Agent can change connections within limits'
        self.query_one('#guided-vm-limits', Static).update(limits + '. Edit limits and connections in Expert.')
        self.vm_title(vm)

    def vm_title(self, vm):
        label = 'Scratch VM · ' + simple_setup.scratch_label(vm)
        if vm['enabled'] and not vm['internet']:
            label += ' · Web off'
        if vm['enabled'] and vm['allow'] and vm['auto_network']:
            label += ' · Agent can change connections'
        self.query_one('#guided-vm', WrappingCollapsible).title = label

    @on(Checkbox.Changed, '#guided-vm-enabled')
    @on(Checkbox.Changed, '#guided-vm-auto')
    @on(Checkbox.Changed, '#guided-vm-web')
    def vm_changed(self, event):
        event.stop()
        if active_ui_owner(self) and self.simple and live_event_control(self, event.checkbox):
            self.sync_vm()

    def sync_vm(self):
        fields = self.screen.query_one(ScratchFields)
        auto = self.query_one('#guided-vm-auto', Checkbox)
        vm = dict(fields.policy, enabled=self.query_one('#guided-vm-enabled', Checkbox).value,
                  internet=self.query_one('#guided-vm-web', Checkbox).value)
        if not vm['allow'] or vm['allow'] == simple_setup.VM_ACTIONS:
            vm['allow'] = list(simple_setup.VM_ACTIONS) if auto.value else []
        if vm != fields.policy:
            fields.update_policy(vm)
            self.read_vm()

    def read_expert(self):
        """Project the current fields. Keep custom Expert grants intact."""
        from .sandbox_tui import WebsiteGroups
        self.read_vm()
        grouped = self.screen.query_one(WebsiteGroups).selected()
        self.extra_hosts = any(host != 'local-model.internal'
                               for host, _ in sandbox.parse_rules(self.screen.query_one('#allowlist', TextArea).text))
        preset = next((p['id'] for p in simple_setup.presets() if set(p['groups']) == set(grouped)), 'custom')
        self.previous_sites = preset.endswith('-previous')
        preset = preset.removesuffix('-previous')
        self.custom_sites = preset == 'custom' or (self.extra_hosts and preset == 'model')
        self.mode = self.select('network').value
        public = self.query_one('#guided-public', Checkbox)
        with public.prevent(Checkbox.Changed):
            public.value = self.mode == 'public-web'
        for key in ('news', 'developer'):
            box = self.query_one('#guided-' + key, Checkbox)
            with box.prevent(Checkbox.Changed):
                box.value = preset in (key, 'both')
        if self.agent != 'opencode':
            search = self.query_one('#guided-search', Checkbox)
            if self.screen.native:
                search.label = 'Built-in web search'
            else:
                mode = self.select('web-mode').value
                search.label = 'Search via Exa' if mode == 'exa' else 'Web search · Providers set in Expert'
            search.value = self.search_box().value
        self.access_changed()
        if self.query('#guided-approval'):
            approval = self.approval().value
            if approval == 'off':
                raise ValueError('YOLO is an Expert setting. Choose an approval mode to return to Simple.')
            self.select('guided-approval').value = approval
        if not self.screen.native:
            connections = self.screen.query_one(HostedProviders).changes
            plugins = [k for k in self.screen.provider_forms if self.screen.query_one('#source-' + k, Checkbox).value]
            local = self.screen.query_one('#local-models', Checkbox).value
            if len(connections) + len(plugins) + local > 1:
                raise ValueError('Choose just one model source to return to Simple. All connections remain in Expert.')
            if connections:
                self.hosted = next(iter(connections.values()))
                self.select('guided-source').value = 'hosted'
            elif plugins:
                self.select('guided-source').value = 'plugin'
            elif local:
                self.select('guided-source').value = 'local'
                ports = self.screen.query_one('#model-ports', Input).value
                if not self.selected or str(self.selected['port']) != ports:
                    self.query_one('#guided-ports', Input).value = ports
            elif self.last_source == 'hosted':
                self.hosted = None
            elif self.last_source == 'local':
                self.selected = None
                self.filter_models()
            self.source_changed()

    def show_step(self, step):
        guided = step != 'expert'
        form = self.screen
        if self.request:
            self.invalidate()
        self.workspace_step.set_mode(guided)
        self.display = guided
        self.screen.query_one('#form-error', Feedback).update('')
        for child, visible in self.expert_display.items():
            child.display = visible and not guided
        form.query_one('#switch-mode', Button).label = 'Expert' if guided else 'Simple'
        form.query_one('#settings-cli').display = not guided
        form.query_one('#open-editor').display = step in ('review', 'expert')
        form.query_one('.settings-actions').set_class(step in ('model', 'access'), '-without-open-client')
        if guided:
            self.step = step
            for key, section in (('model', 'model'), ('access', 'permissions'), ('review', 'review')):
                self.query_one('#guided-' + section).display = key == step
            quick = self.workspace_step.saved_setup or self.editing_row
            number, title, action = {
                'model': (2, self.model_title, 'Review' if quick else 'Choose access'),
                'access': (3, 'Access', 'Review'),
                'review': (4, 'Review', 'Create and start'),
            }[step]
            caption = f"Simple · {number} of 4 · {title} · {primary_workspace.AGENTS[self.agent]} · {form.draft['name']}"
            if step == 'model' and form.native:
                auth = next(iter(form.query('#primary-auth')), None)
                if auth:
                    section = auth.query_ancestor(Collapsible)
                    section.display = True
                    section.collapsed = False
            if step == 'access':
                self.access_changed()
            focus = {'model': '#primary-auth' if form.native else '#guided-source',
                     'access': '#guided-unrestricted' if self.mode == 'unrestricted' else '#guided-public' if self.mode == 'public-web' or self.custom_sites else '#guided-news',
                     'review': '#edit-workspace'}[step]
        else:
            caption = 'Review sandbox · Expert · 2 of 2'
            action = 'Create and start sandbox'
            focus = '#primary-auth' if form.native else '#hosted-section > CollapsibleTitle'
        form.query_one('#review-title', Label).update(Text(caption))
        form.query_one('#apply', Button).label = action
        self.toggle_plugins()
        field = next(iter(form.query(focus)), form.query_one('#apply'))
        field.focus(scroll_visible=False)
        form.query_one('.form', VerticalScroll).scroll_home(animate=False)

    def toggle_plugins(self):
        if self.screen.native:
            return
        section = self.screen.query_one('#hosted-section', Collapsible)
        show = self.simple and self.step == 'model' and self.source == 'plugin'
        section.set_class(show, 'focused-setting')
        if show:
            section.collapsed = False
        section.display = show or not self.simple
        if not self.simple or show:
            for child in section.query_one('Contents').children:
                child.display = not self.simple or child.has_class('plugin-setting')
                if self.agent in ('hermes', 'opencode') and child.has_class('plugin-setting'):
                    box = child.query_one(Checkbox)
                    name = box.id.removeprefix('source-')
                    route = self.screen.provider_forms[name].get('inference') or {}
                    if show and not sandbox.chat_protocol(self.agent, route):
                        child.display = False
            if show:
                usable = any(p.display for p in section.query('.plugin-setting'))
                self.query_one('#guided-plugin-help', Static).update(
                    'Use one provider. Prompts can go to its service.' if usable else
                    'No compatible plugins. Install a provider in Library or choose another model source.')

    @on(Select.Changed, '#guided-source')
    def source_changed(self):
        for source in ('local', 'hosted', 'plugin'):
            self.query_one('#guided-' + source).display = self.source == source
        if self.hosted:
            self.query_one('#guided-connect', Button).label = 'Change ' + hosted_models.PROVIDERS[self.hosted['provider']] + '…'
        else:
            self.query_one('#guided-connect', Button).label = 'Connect hosted provider…'
        if self.source != 'local' and self.request:
            self.invalidate()
        self.toggle_plugins()

    def connected(self, value):
        if value and active_ui_owner(self):
            self.hosted = value
            self.source_changed()

    @on(Input.Changed, '#guided-ports')
    def invalidate(self):
        self.request = None
        self.models = []
        self.selected = None
        self.query_one('#guided-results').display = False
        self.query_one('#guided-status', Static).update('Check only these ports on this computer.')
        self.query_one('#guided-problems', Feedback).update('')

    @on(Input.Submitted, '#guided-ports')
    def submit_ports(self, event):
        event.stop()
        self.find()

    @work(exclusive=True, group='guided-discovery', exit_on_error=False)
    async def find(self):
        self.request = request = object()
        ports = self.query_one('#guided-ports', Input).value.strip()
        status = self.query_one('#guided-status', Static)
        status.update('Checking local servers…')
        try:
            result = await asyncio.to_thread(local_chat.discover, {'ports': ports})
        except (ValueError, OSError) as exc:
            result = {'models': [], 'errors': [{'message': str(exc), 'needs_key': False}]}
        if (not active_ui_owner(self) or request is not self.request or
                ports != self.query_one('#guided-ports', Input).value.strip()):
            return
        self.request = None
        self.models = result['models'] + [{'port': e['port'], 'id': None, 'name': 'Server key required'}
                                        for e in result['errors'] if e['needs_key']]
        self.selected = next((m for m in self.models if m == self.selected), None)
        self.query_one('#guided-results').display = bool(self.models)
        self.query_one('#guided-filter').display = len(self.models) > 4
        count = len(result['models'])
        status.update(f"{count} chat model{'s' if count != 1 else ''} found. Other models on this server may be accessible."
                      if count else 'No chat models available.')
        self.query_one('#guided-problems', Feedback).update('\n'.join(e['message'] for e in result['errors']
                                                                    if not e['needs_key']))
        self.query_one('#guided-filter', Input).value = ''
        self.filter_models()
        self.query_one('#guided-model-result' if self.models else '#guided-ports').focus()
        if not self.models:
            self.call_after_refresh(self.query_one('#guided-problems').scroll_visible, animate=False)

    @on(Input.Changed, '#guided-filter')
    def filter_models(self):
        query = self.query_one('#guided-filter', Input).value.casefold().strip()
        picker = self.select('guided-model-result')
        matches = [(Text(f"{m['name']} · {m['id']} · {m['port']}" if m['id'] and m['id'] != m['name']
                         else f"{m['name']} · {m['port']}"), i) for i, m in enumerate(self.models)
                   if query in f"{m['name']} {m['id']} {m['port']}".casefold()]
        with picker.prevent(Select.Changed):
            picker.set_options(matches)
            picker.value = next((i for _, i in matches if self.models[i] == self.selected), Select.NULL)
        self.choice_help()

    @on(Select.Changed, '#guided-model-result')
    def model_selected(self, event):
        if event.value != event.select.value:
            return
        if event.value is Select.NULL:
            self.selected = None
        elif event.value < len(self.models):
            self.selected = self.models[event.value]
        self.choice_help()

    def choice_help(self):
        model = self.selected
        self.query_one('#guided-key').display = bool(model and not model['id'])
        hint = ''
        if model:
            if model['id']:
                hint = f"Selected · {model['id']} · Port {model['port']}"
            else:
                hint = 'Choose a key, then select a model after startup.'
        self.query_one('#guided-current', Static).update(hint)

    def choose_key(self, keys):
        if keys is not None and active_ui_owner(self):
            self.screen.local_key_choices = keys
            if self.selected['port'] in keys:
                self.query_one('#guided-current', Static).update('Key selected · Choose a model after startup.')

    def search_box(self):
        field = (self.agent + '-web-search') if self.screen.native else 'web-enabled'
        return self.screen.query_one('#' + field, Checkbox)

    def approval(self):
        return self.select('native-approval' if self.screen.native else 'approval')

    @property
    def site_preset(self):
        if self.custom_sites:
            return 'custom'
        news = self.query_one('#guided-news', Checkbox).value
        developer = self.query_one('#guided-developer', Checkbox).value
        if developer:
            key = 'both' if news else 'developer'
            return key + '-previous' if self.previous_sites else key
        return 'news' if news else 'model'

    def set_unrestricted(self, unrestricted):
        self.mode = 'unrestricted' if unrestricted else 'allowlist'
        public = self.query_one('#guided-public', Checkbox)
        with public.prevent(Checkbox.Changed):
            public.value = False
        self.access_changed()

    @on(Checkbox.Changed, '#guided-public')
    def public_changed(self, event):
        self.mode = 'public-web' if event.value else 'allowlist'
        self.access_changed()

    @on(Checkbox.Changed, '#guided-news')
    @on(Checkbox.Changed, '#guided-developer')
    def access_changed(self):
        preset = self.site_preset if self.mode == 'allowlist' else self.mode
        self.query_one('#guided-public').display = self.mode != 'unrestricted'
        if preset in ('news', 'model'):
            self.previous_sites = False
        restricted = preset == 'model'
        self.query_one('#guided-groups').display = not self.custom_sites and self.mode == 'allowlist'
        self.query_one('#guided-unrestricted', Button).label = (
            'Restore restrictions' if self.mode == 'unrestricted' else 'Allow unrestricted access…')
        self.query_one('#guided-sites').display = preset.removesuffix('-previous') in ('news', 'developer', 'both')
        if self.query('#guided-search'):
            search = self.query_one('#guided-search', Checkbox)
            search.disabled = restricted
            if restricted:
                search.value = False
            self.query_one('#guided-search-help', Static).update(
                'Select a website group to enable search.' if restricted else
                'Queries leave this computer. Results may include content from other sites.')
        hint = {
            'model': 'No website groups. Required model and sign-in services remain available.',
            'news': 'News and press, reference and science. Allowed sites can receive uploads.',
            'developer': 'Docker Hub, GitHub, Python, npm, Rust and Read the Docs. Sites can receive uploads.',
            'developer-previous': 'Developer sites without Docker Hub. Sites can receive uploads.',
            'both-previous': 'Both groups without Docker Hub. Sites can receive uploads.',
            'both': 'Both groups are allowed. Sites in either group can receive uploads.',
            'custom': 'Custom sites set in Expert. Allowed sites can receive uploads.',
            'public-web': settings_catalog.NETWORK_HELP['public-web'],
            'unrestricted': 'Unrestricted · Any reachable website or local service can receive data.',
        }[preset]
        if self.extra_hosts and self.mode != 'unrestricted':
            hint += ' Additional destinations set in Expert remain enabled.'
        self.query_one('#guided-access-help', Static).update(hint)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if not active_ui_owner(self) or not live_event_control(self, event.button):
            return
        action = event.button.id
        if action == 'guided-find':
            self.find()
        elif action == 'guided-key':
            self.app.push_screen(LocalKeysDialog([self.selected['port']], draft=self.screen.local_key_choices),
                                 self.choose_key)
        elif action == 'guided-connect':
            providers = {k: v for k, v in hosted_models.PROVIDERS.items() if self.agent == 'pi' or k != 'amazon-bedrock'}
            self.app.push_screen(ProviderDialog(providers=providers), self.connected)
        elif action == 'guided-sites':
            groups = next(row['groups'] for row in simple_setup.presets() if row['id'] == self.site_preset)
            self.app.push_screen(AllowedSites(groups))
        elif action == 'guided-unrestricted':
            if self.mode == 'unrestricted':
                self.set_unrestricted(False)
                return
            from .sandbox_tui import Confirm
            self.app.push_screen(Confirm('Allow access to any reachable website and local network service? '
                                         'This permits uploads. For specific destinations, use Expert.',
                                         'Allow unrestricted', confirm_by_default=False,
                                         on_choice=lambda yes: self.set_unrestricted(True) if yes else None))
        elif action.startswith('edit-'):
            self.editing_row = True
            target = action[5:]
            if target == 'workspace':
                self.screen.dismiss()
            else:
                self.show_step(target)

    def sync(self, *, strict):
        """Write just the simple fields into the existing form before its normal validation."""
        form = self.screen
        self.sync_vm()
        if not form.native:
            port = ''
            self.last_source = self.source
            if self.source == 'local':
                if strict and (self.request or not self.selected):
                    raise ValueError('Use Find models, then select a chat model.')
                if strict and self.selected['id'] is None and self.selected['port'] not in form.local_key_choices:
                    raise ValueError('Choose a key for this server or select a different model.')
                port = str(self.selected['port']) if self.selected else self.query_one('#guided-ports', Input).value.strip()
                form.query_one('#model-ports', Input).value = port or '8000'
            if self.source == 'hosted' and strict and not self.hosted:
                raise ValueError('Connect a hosted provider before continuing.')
            if self.source != 'plugin':
                for name in form.provider_forms:
                    form.query_one('#source-' + name, Checkbox).value = False
            elif strict and sum(form.query_one('#source-' + k, Checkbox).value for k in form.provider_forms) != 1:
                raise ValueError('Select one compatible provider plugin or use Expert for multiple sources.')
            form.query_one('#local-models', Checkbox).value = self.source == 'local' and bool(self.selected)
            hosted = form.query_one(HostedProviders)
            changes = {self.hosted['provider']: self.hosted} if self.source == 'hosted' and self.hosted else {}
            if hosted.changes != changes:
                hosted.changes = changes
                hosted.call_later(hosted.render_rows)
        preset = self.site_preset
        if strict and self.mode == 'allowlist' and self.extra_hosts and preset == 'model':
            raise ValueError('Remove the additional destinations in Expert to limit access to required services.')
        self.select('network').value = self.mode
        groups = next((p['groups'] for p in simple_setup.presets() if p['id'] == preset), None)
        if groups is not None:
            for member in form.query('Checkbox.website-category-member'):
                member.value = member.id.removeprefix('category-') in groups
        if self.query('#guided-search'):
            self.search_box().value = self.query_one('#guided-search', Checkbox).value
        if self.query('#guided-approval'):
            self.approval().value = self.select('guided-approval').value

    def apply_selection(self, draft):
        if (self.selected and self.selected['id'] and self.source == 'local'
                and str(self.selected['port']) == draft.get('local_model_ports')):
            draft['_local_selection'] = {'port': self.selected['port'], 'id': self.selected['id']}

    def advance(self):
        try:
            if self.step == 'review':
                draft, keys = self.reviewed
                if draft.get('_new_workspace'):
                    creation_workspace.check(draft['workspace'], draft['_new_workspace'])
                draft['open_editor'] = self.screen.query_one('#open-editor', Checkbox).value
                self.screen.review_creation(draft, keys)
                return
            self.sync(strict=True)
            if self.step == 'model' and not (self.workspace_step.saved_setup or self.editing_row):
                self.show_step('access')
                return
            draft, keys = self.screen.collect()
            draft['_guided'] = True
            draft['_search_keys_changed'] = bool(keys)
            self.apply_selection(draft)
            simple_setup.validate(draft, self.source)
            draft['workspace'], draft['_new_workspace'] = creation_workspace.requested(
                draft['workspace'], mkdir=draft['mkdir'])
            if draft['mkdir'] and not draft['_new_workspace']:
                raise ValueError('The workspace now exists. Go back to Workspace to confirm using the existing folder.')
            self.reviewed = draft, keys
            self.query_one('#guided-summary', Details).set_rows(
                [(row['label'], row['value']) for row in simple_setup.review(draft)])
            self.show_step('review')
            self.editing_row = False
        except (ValueError, OSError) as error:
            feedback = self.screen.query_one('#form-error', Feedback)
            feedback.update(str(error))
            self.call_after_refresh(feedback.scroll_visible, animate=False)

    def previous(self):
        if not self.simple:
            return False
        if self.step == 'model':
            self.sync(strict=False)
            if self.request:
                self.invalidate()
            return False
        if self.step == 'review':
            self.show_step('model' if self.workspace_step.saved_setup else 'access')
        else:
            self.show_step('model')
        return True
