"""Shared hosted-provider forms for creation and live sandbox settings."""
import asyncio
import subprocess
from textual import on, work
from textual.message import Message
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option
from rich.text import Text
from .reviewer_ui import ReviewerFields
from . import hosted_models, settings_effects, editor_settings
from .credentials_ui import CredentialFields, choice_key_caption, key_caption
from .settings_catalog import HOSTED_PROVIDERS_LABEL, LOCAL_MODELS_LABEL
from .tui_widgets import EntryDialog, Feedback, live_ui_owner


def local_models_title(enabled):
    return LOCAL_MODELS_LABEL + (' · On' if enabled else ' · Off')


def hosted_provider_names(connected=()):
    return ', '.join(label for provider, label in hosted_models.PROVIDERS.items() if provider not in connected)


class ProviderDialog(EntryDialog):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = '''
    ProviderDialog, ModelDialog { align: center middle; }
    .model-dialog { width: 88; max-width: 94%; height: auto; max-height: 95%; padding: 1 2; background: #34383d; border: solid #f2b544; }
    .model-fields { height: auto; min-height: 1; }
    .model-dialog Static { height: auto; }
    .provider-specific { height: auto; }
    '''

    def __init__(self, value=None, providers=None):
        super().__init__()
        self.value = dict(value or {})
        self.providers = hosted_models.PROVIDERS if providers is None else providers

    def compose(self):
        v = self.value
        selected_provider = v.get('provider') or next(iter(self.providers))
        with Vertical(classes='model-dialog key-dialog'):
            yield Label(('Connection · ' + hosted_models.PROVIDERS[v['provider']]) if v.get('provider')
                        else 'Connect a model provider', classes='title')
            with VerticalScroll(classes='model-fields key-dialog-fields'):
                with Vertical(classes='setting'):
                    yield Label('Provider')
                    yield Select([(label, provider) for provider, label in self.providers.items()],
                                 value=selected_provider, allow_blank=False,
                                 disabled=bool(v.get('provider')), id='hosted-provider')
                    yield Static('Uses pi.dev for Pi’s model catalogue.', classes='setting-help')
                with Vertical(id='azure-fields', classes='provider-specific'):
                    with Vertical(classes='setting'):
                        yield Label('Azure / Foundry endpoint')
                        yield Input(v.get('endpoint',''), placeholder='https://RESOURCE.openai.azure.com/openai/v1', id='hosted-endpoint')
                        yield Static('Use the inference endpoint from your Azure deployment.', classes='setting-help')
                with Vertical(id='bedrock-fields', classes='provider-specific'):
                    with Vertical(classes='setting'):
                        yield Label('AWS region')
                        yield Input(v.get('region',''), placeholder='eu-west-1', id='hosted-region')
                    with Vertical(classes='setting'):
                        yield Label('Authentication')
                        yield Select([('Bedrock bearer token','bearer'),('AWS access keys','iam')], value=v.get('method','bearer'), allow_blank=False, id='hosted-method')
                with Vertical(id='hosted-key-field', classes='setting'):
                    yield CredentialFields('hosted-key',
                                           binding=self.credential_binding({**v, 'provider': selected_provider}),
                                           choice=v.get('credential') or {'key':v.get('key','')})
                    if v.get('has_key'):
                        yield Static('Leave blank to keep the assigned key.', classes='setting-help')
                with Vertical(id='iam-fields', classes='provider-specific'):
                    for field, label in [('access_key','AWS access key ID'),('secret_key','AWS secret access key'),('session_token','AWS session token · for temporary credentials')]:
                        with Vertical(classes='setting'):
                            yield Label(label)
                            yield Input(v.get(field,''), password=True, id='hosted-'+field)
                    yield Static('Leave all three empty to keep saved AWS keys. Temporary credentials must be replaced when they expire.', classes='setting-help')
                yield Feedback('', id='hosted-error', markup=False, classes='error')
            with Horizontal(classes='buttons dialog-actions'):
                yield Button('Cancel', id='hosted-cancel')
                yield Button('Use key', id='hosted-save', variant='primary')

    def on_mount(self):
        self.sync()

    def credential_binding(self, value):
        try:
            return hosted_models.credential_scope(value)
        except ValueError:
            return None

    @on(Select.Changed, '#hosted-provider')
    @on(Select.Changed, '#hosted-method')
    @on(Input.Changed, '#hosted-endpoint')
    @on(Input.Changed, '#hosted-region')
    def sync(self):
        provider = self.query_one('#hosted-provider', Select).value
        iam = provider == 'amazon-bedrock' and self.query_one('#hosted-method', Select).value == 'iam'
        self.query_one('#azure-fields').display = provider == 'azure'
        self.query_one('#bedrock-fields').display = provider == 'amazon-bedrock'
        self.query_one('#iam-fields').display = iam
        self.query_one('#hosted-key-field').display = not iam
        self.query_one('#hosted-save', Button).label = 'Save connection' if iam else 'Use key'
        self.query_one(CredentialFields).set_binding(self.credential_binding({
            'provider': provider, 'endpoint': self.query_one('#hosted-endpoint', Input).value,
            'region': self.query_one('#hosted-region', Input).value, 'method': self.query_one('#hosted-method', Select).value,
        }))

    def action_cancel(self): self.dismiss(None)

    @on(Button.Pressed)
    def pressed(self,event):
        event.stop()
        if event.button.id == 'hosted-cancel': self.action_cancel()
        elif event.button.id == 'hosted-save':
            try:
                value = {**self.value, 'provider': self.query_one('#hosted-provider',Select).value,
                         'method': self.query_one('#hosted-method',Select).value}
                for field in ('access_key','secret_key','session_token','endpoint','region'):
                    value[field] = self.query_one('#hosted-'+field,Input).value.strip()
                value.pop('credential', None)
                value['key'] = ''
                if not (value['provider'] == 'amazon-bedrock' and value['method'] == 'iam'):
                    fields = self.query_one(CredentialFields)
                    choice = fields.collect()
                    value['key'] = choice.get('key', '')
                    if choice and fields.binding:
                        value['credential'] = choice
                value = hosted_models.validate(value)
                if not value.get('configured') and not value.get('has_key'):
                    if value['provider'] == 'amazon-bedrock' and value['method'] == 'iam':
                        if not value['access_key'] or not value['secret_key']: raise ValueError('Enter the AWS access key and secret key.')
                    elif not value['key'] and not value.get('credential'):
                        fields.require_key()
                        return
                self.dismiss(value)
            except ValueError as error:
                feedback = self.query_one('#hosted-error', Feedback)
                feedback.update(str(error))
                feedback.scroll_visible(animate=False)


class HostedProviders(Vertical):
    class Changed(Message):
        """The configured provider list changed."""


    DEFAULT_CSS = '''
    HostedProviders, .hosted-list { height: auto; }
    .hosted-row { height: auto; margin-bottom: 1; padding: 1 3; background: #24292f; }
    .hosted-row Static { height: auto; }
    .hosted-row .buttons { height: auto; min-height: 1; }
    '''

    def __init__(self, name=None, changes=None):
        super().__init__()
        self.sandbox_name = name
        self.changes = dict(changes or {})
        self.saved = {}
        self.connection_revision = 0
        self.applied_revisions = {}
        self.busy = False

    def compose(self):
        yield Static(HOSTED_PROVIDERS_LABEL, classes='group-title model-group-title')
        yield Vertical(classes='hosted-list', id='hosted-list')
        with Vertical(classes='setting'):
            yield Static(hosted_provider_names(), id='hosted-available', markup=False,
                         classes='available-providers')
            yield Button('Connect hosted provider…', id='hosted-add')
            yield Static('Choose a model after the sandbox starts.' if not self.sandbox_name else
                'Choose a model for this sandbox after connecting.', classes='setting-help')
        yield Static('',id='hosted-message',markup=False, classes='setting-help')

    async def on_mount(self):
        self.query_one('#hosted-message').display = False
        if self.sandbox_name and hasattr(self.app.service, 'hosted_request'): self.load()
        else: await self.render_rows()

    @work(exclusive=True, group='hosted-load')
    async def load(self):
        try:
            reply = await asyncio.to_thread(self.app.service.hosted_request, self.sandbox_name, 'status')
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if live_ui_owner(self) and not self.connection_revision:
                self.show_message(str(error))
            return
        if not live_ui_owner(self):
            return
        # A connection job can finish before this initial status read returns.
        self.saved.update({row['provider']: row for row in reply['providers']
                           if row['configured'] and row['provider'] not in self.applied_revisions})
        await self.render_rows()

    def show_message(self, text):
        message = self.query_one('#hosted-message', Static)
        message.update(text)
        message.display = bool(text)

    async def render_rows(self):
        if not live_ui_owner(self):
            return
        target = self.query_one('#hosted-list', Vertical)
        request = self._row_refresh = object()
        await target.remove_children()
        if self._row_refresh is not request or not live_ui_owner(target):
            return
        connected = {**self.saved, **self.changes}
        rows = []
        for provider in hosted_models.PROVIDERS:
            if provider not in connected:
                continue
            value = connected[provider]
            labels = [Static(hosted_models.PROVIDERS[provider], markup=False)]
            if assignment := value.get('assignment'):
                labels.append(Static(key_caption(assignment['label']), markup=False))
            elif choice := value.get('credential'):
                labels.append(Static(choice_key_caption(hosted_models.credential_scope(value), choice), markup=False))
            edit_label = 'Change key…' if self.sandbox_name and provider in hosted_models.ENDPOINTS else 'Connection…'
            buttons = [Button(edit_label, name='edit:'+provider), Button('Remove', name='remove:'+provider)]
            if self.sandbox_name:
                buttons.append(Button('Choose model…', name='model:'+provider))
            rows.append(Vertical(*labels, Horizontal(*buttons, classes='buttons'), classes='hosted-row'))
        if rows:
            await target.mount(*rows)
            if self._row_refresh is not request or not live_ui_owner(target):
                return
        available = self.query_one('#hosted-available', Static)
        names = hosted_provider_names(connected)
        available.update('Available to connect · ' + names if connected and names else names)
        available.display = bool(names)
        add = self.query_one('#hosted-add', Button)
        add.disabled = self.busy
        add.parent.display = bool(names)
        self.post_message(self.Changed())

    @on(Button.Pressed)
    def pressed(self,event):
        event.stop()
        if self.busy: return
        action = event.button.name or event.button.id
        if action == 'hosted-add':
            available = {provider: label for provider, label in hosted_models.PROVIDERS.items()
                         if provider not in self.saved and provider not in self.changes}
            if available:
                self.app.push_screen(ProviderDialog(providers=available), self.changed)
        elif action.startswith('edit:'):
            provider = action.split(':')[1]
            self.app.push_screen(ProviderDialog({**self.saved,**self.changes}[provider]), self.changed)
        elif action.startswith('remove:'):
            provider = action.split(':')[1]
            if self.sandbox_name:
                from .sandbox_tui import Confirm
                self.app.push_screen(Confirm('Remove '+hosted_models.PROVIDERS[provider]+' credentials and its provider network rules?', 'Remove', confirm_by_default=False, on_choice=lambda yes: self.remove(provider) if yes else None))
            else:
                self.changes.pop(provider,None); self.call_later(self.render_rows)
        elif action.startswith('model:'):
            self.app.push_screen(ModelDialog(self.sandbox_name,action.split(':')[1]))

    def changed(self,value):
        if value is None: return
        if self.sandbox_name: self.save(value)
        else:
            self.changes[value['provider']] = value
            self.call_later(self.render_rows)

    def save(self,value):
        app, name = self.app, self.sandbox_name
        provider = value['provider']
        target = ('hosted', name, provider)
        self.connection_revision += 1
        revision = self.connection_revision
        before = self.saved.get(provider)
        routing = hosted_models.connection(value)
        credentials_only = before is not None and all(before.get(key) == val for key, val in routing.items())
        def save(log):
            reply = app.service.hosted_save(name, value)
            mode = editor_settings.load(app.state_root / name)['mode']
            message = ('Credentials saved for subsequent requests.' if credentials_only else
                settings_effects.bullets(['Connection saved.', settings_effects.reconnect(mode)[0], 'Choose a model for the chat.']))
            log(message)
            return reply, message
        def choose_model(_):
            if not credentials_only and app.is_running and app.latest_connection_jobs.get(target) is job:
                app.push_screen(ModelDialog(name, provider))
        job = app.start_task(name, 'Save ' + hosted_models.PROVIDERS[provider] + ' connection', save,
                             working='Saving connection', on_success=choose_model,
                             on_complete=lambda job: self.connection_completed(provider, revision, job),
                             followup_label='Return to connections' if credentials_only else 'Choose a chat model')
        if job is None:
            self.connection_revision -= 1
        else:
            app.latest_connection_jobs[target] = job

    def connection_completed(self, provider, revision, job):
        if not live_ui_owner(self) or revision < self.applied_revisions.get(provider, 0):
            return
        if job.result == 'Complete':
            connection, message = job.value
            self.applied_revisions[provider] = revision
            if connection is None:
                self.saved.pop(provider, None)
            else:
                self.saved[provider] = connection
            self.call_later(self.render_rows)
        elif job.result == 'Failed':
            message = job.error
        else:
            return
        if revision == self.connection_revision:
            self.show_message(message)

    def remove(self,provider):
        app, name = self.app, self.sandbox_name
        self.connection_revision += 1
        revision = self.connection_revision
        def remove(log):
            app.service.hosted_remove(name, provider)
            mode = editor_settings.load(app.state_root / name)['mode']
            message = settings_effects.bullets(['Connection removed.', settings_effects.reconnect(mode)[0], 'Select another model in affected chats.'])
            log(message)
            return None, message
        job = app.start_task(name, 'Remove ' + hosted_models.PROVIDERS[provider] + ' connection', remove,
                             working='Removing connection', on_success=lambda _: None,
                             on_complete=lambda job: self.connection_completed(provider, revision, job),
                             followup_label='Return to connections')
        if job is None:
            self.connection_revision -= 1
        else:
            app.latest_connection_jobs['hosted', name, provider] = job


class ModelDialog(EntryDialog):
    BINDINGS = [('escape','cancel','Cancel')]
    LATER = object()
    DEFAULT_CSS = '''
    ModelDialog { align: center middle; }
    ModelDialog #model-results { height: auto; max-height: 8; margin-bottom: 1; }
    ModelDialog .model-dialog { width: 96; max-width: 94%; height: 94%; max-height: 44; padding: 1 2; background: #34383d; border: solid #f2b544; }
    ModelDialog .plugin-model-dialog { height: 26; max-height: 94%; }
    ModelDialog .model-fields { height: 1fr; min-height: 1; }
    ModelDialog #model-error.error { color: #ff9184; text-style: bold; }
    ModelDialog Static { height: auto; }
    '''

    def __init__(self, name, provider, *, plugin_label=None, optional=False, approval_model=None,
                 offer_later=False):
        super().__init__()
        self.sandbox_name, self.provider = name,provider
        self.plugin_label, self.optional = plugin_label, optional
        self.offer_later = offer_later
        self.catalogue_request = None
        self.apply_request = None
        self.approval_model = approval_model
        self.models = []; self.filtered = []; self.busy = False

    def compose(self):
        classes = 'model-dialog plugin-model-dialog' if self.plugin_label else 'model-dialog'
        with Vertical(classes=classes):
            yield Label('Choose a model · ' + (self.plugin_label or hosted_models.PROVIDERS[self.provider]),
                        classes='title', markup=False)
            with Vertical(classes='setting'):
                yield Label('Search models')
                yield Input(id='model-search')
            with VerticalScroll(classes='model-fields'):
                yield OptionList(id='model-results')
                yield Static('',id='model-details',markup=False,classes='setting')
                if not self.plugin_label and self.provider == 'azure':
                    with Vertical(classes='setting'):
                        yield Label('Azure deployment name for the selected model')
                        yield Input(id='model-deployment')
                        yield Static('Select the underlying model above, then enter its deployment name from Azure.',classes='setting-help')
                if not self.plugin_label and self.provider == 'amazon-bedrock':
                    with Vertical(classes='setting'):
                        yield Label('Bedrock model / inference profile ID or ARN · optional')
                        yield Input(id='model-profile')
                        yield Static('Leave empty to use the exact catalogue ID. For a custom profile, select its underlying model above.',classes='setting-help')
                if not self.plugin_label:
                    yield Static('The catalogue supplies model capabilities and limits.',classes='section-intro')
                    with Vertical(classes='setting'):
                        yield Button('Test selected model · sends a short request', id='model-test', disabled=True)
                if self.approval_model is not None:
                    yield Static('The default chat model applies to new conversations.', classes='section-intro')
                    yield ReviewerFields(self.sandbox_name, self.approval_model, save_on_choice=True)
                else:
                    yield Static('Default for new conversations only.', classes='section-intro')
            yield Static('Loading catalogue…',id='model-error',markup=False)
            if self.offer_later:
                yield Static('Later keeps this choice in Jobs. Skip keeps the current default.', classes='setting-help')
            with Horizontal(classes='buttons dialog-actions'):
                yield Button('Refresh catalogue', id='model-refresh')
                yield Static('', classes='action-spacer')
                if self.offer_later:
                    yield Button('Later', id='model-later')
                yield Button('Skip' if self.optional else 'Cancel',id='model-cancel')
                yield Button('Use as default',id='model-save',variant='primary',disabled=True)

    def on_mount(self):
        self.catalogue_request = object()
        self.load(self.catalogue_request, not self.plugin_label)
        if self.approval_model is not None:
            self.query_one(ReviewerFields).load()
    def action_cancel(self):
        if not self.busy:
            self.dismiss(self.LATER if self.offer_later else None)

    def refresh_catalogue(self):
        app, name, provider = self.app, self.sandbox_name, self.provider
        plugin = self.plugin_label
        generation = object()
        request = app.service.plugin_model if plugin else app.service.hosted_request
        def refresh(log):
            reply = request(name, 'catalogue', provider=provider, refresh=True)
            log(f'Refreshed catalogue: {len(reply["models"])} models.')
            for model in reply['models']:
                log(model['id'])
            if reply.get('warning'):
                log(reply['warning'])
            return reply
        def completed(job):
            if not live_ui_owner(self) or self.catalogue_request is not generation:
                return
            if job.result == 'Complete':
                self.show_catalogue(job.value)
            elif job.result == 'Failed':
                self.show_model_status(job.error, error=True)
        def review(_):
            if app.is_running and self.catalogue_request is generation and not (
                    live_ui_owner(self) and self.is_active):
                app.push_screen(ModelDialog(name, provider, plugin_label=plugin))
        previous = self.catalogue_request
        self.catalogue_request = generation
        job = app.start_task(name, 'Refresh model catalogue', refresh, working='Refreshing catalogue',
                             on_complete=completed, on_success=review, followup_label='Review model catalogue')
        if job is None:
            self.catalogue_request = previous

    def show_catalogue(self, reply):
        results = self.query_one('#model-results', OptionList)
        index = results.highlighted
        selected = self.filtered[index]['id'] if index is not None else None
        self.models = reply['models']
        self.filter_models()
        if selected is not None:
            results.highlighted = next((i for i, model in enumerate(self.filtered) if model['id'] == selected), None)
        self.show_model_status(reply.get('warning', ''))

    def show_model_status(self, message, *, error=False):
        status = self.query_one('#model-error', Static)
        status.set_class(error, 'error')
        status.update(message)

    @work(exclusive=True,group='catalogue')
    async def load(self, generation, refresh=False):
        if not live_ui_owner(self) or generation is not self.catalogue_request:
            return
        self.show_model_status('Refreshing catalogue…' if refresh else 'Loading catalogue…')
        try:
            request = self.app.service.plugin_model if self.plugin_label else self.app.service.hosted_request
            reply = await asyncio.to_thread(request, self.sandbox_name, 'catalogue', provider=self.provider, refresh=refresh)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if live_ui_owner(self) and generation is self.catalogue_request:
                self.show_model_status(str(error), error=True)
            return
        if live_ui_owner(self) and generation is self.catalogue_request:
            self.show_catalogue(reply)

    @on(Input.Changed,'#model-search')
    def filter_models(self):
        text = self.query_one('#model-search',Input).value.lower()
        self.filtered = [m for m in self.models if text in (m['id']+' '+m['name']).lower()]
        results = self.query_one('#model-results',OptionList)
        results.clear_options()
        results.add_options([Option(Text(m['name'] + ' · ' + m['id'] if m['name'] != m['id'] else m['id']), id=str(i))
                             for i, m in enumerate(self.filtered)])
        results.display = bool(self.filtered)
        results.highlighted = None
        if not self.plugin_label:
            self.query_one('#model-test',Button).disabled = True
        self.query_one('#model-save',Button).disabled = True
        empty = ('No models found. Check your provider key and refresh the catalogue.' if self.plugin_label and not self.models
                 else 'No models match your search.' if self.plugin_label
                 else 'No matching model. Refresh the catalogue or add the model to Pi’s models.json.')
        self.query_one('#model-details',Static).update('Select a model to see its limits and set it as the default.'
                                                      if self.filtered else empty)

    @on(OptionList.OptionHighlighted,'#model-results')
    def highlighted(self,event):
        choices = event.option_list
        if (not choices.is_attached or choices.highlighted != event.option_index
                or event.option_index >= choices.option_count
                or choices.get_option_at_index(event.option_index) is not event.option):
            return
        model = self.filtered[event.option_index]
        self.query_one('#model-details',Static).update(f"{model['contextWindow']:,} context tokens · {model['maxTokens']:,} output tokens · " + ', '.join(model['input']) + (' · reasoning' if model['reasoning'] else ''))
        self.query_one('#model-save',Button).disabled = False
        if not self.plugin_label:
            self.query_one('#model-test',Button).disabled = False

    @on(Button.Pressed)
    def pressed(self,event):
        event.stop()
        if self.busy: return
        if event.button.id == 'model-cancel': self.dismiss(None)
        elif event.button.id == 'model-later': self.action_cancel()
        elif event.button.id == 'model-refresh': self.refresh_catalogue()
        elif event.button.id in ('model-save','model-test'): self.apply(event.button.id == 'model-test')

    def apply(self,test):
        index = self.query_one('#model-results',OptionList).highlighted
        if index is None:
            return
        app, name, provider = self.app, self.sandbox_name, self.provider
        model = self.filtered[index]['id']
        plugin = self.plugin_label
        def target_fields():
            if not plugin and provider == 'azure':
                return {'deployment': self.query_one('#model-deployment', Input).value.strip()}
            if not plugin and provider == 'amazon-bedrock':
                return {'profile_id': self.query_one('#model-profile', Input).value.strip()}
            return {}

        fields = target_fields()
        def apply(log):
            if test:
                app.service.hosted_test(name, provider, model, **fields)
                log('The model responded successfully.')
            elif plugin:
                app.service.plugin_model(name, 'select', provider=provider, model=model)
                log('Selected chat model: ' + model)
            else:
                app.service.hosted_select(name, provider, model, **fields)
                log('Selected chat model: ' + model)
            return model
        generation = object()
        def completed(job):
            if not live_ui_owner(self) or self.apply_request is not generation:
                return
            if job.result == 'Complete':
                message = f'{model} responded successfully.' if test else f'Selected chat model: {model}'
                self.show_model_status(message)
            elif job.result == 'Failed':
                self.show_model_status(job.error, error=True)
        def applied(value):
            if test or not live_ui_owner(self) or not self.is_active or self.apply_request is not generation:
                return
            highlighted = self.query_one('#model-results', OptionList).highlighted
            if (highlighted is not None and self.filtered[highlighted]['id'] == value
                    and target_fields() == fields):
                self.dismiss(value)
        previous = self.apply_request
        self.apply_request = generation
        job = app.start_task(name, ('Test ' if test else 'Select ') + model, apply,
                             working='Testing model' if test else 'Selecting model', on_complete=completed,
                             on_success=applied, followup_label='Return to model selection')
        if job is None:
            self.apply_request = previous
