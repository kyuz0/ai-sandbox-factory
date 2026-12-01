"""Portable settings dialogs and the existing creation form's imported draft."""
import copy
from pathlib import Path

from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from . import connector_settings, editor_settings, host_platform, settings_archive, settings_transfer
from .file_browser import PathField
from .operations import DEFAULT_SETTINGS
from .sandbox_options import options
from .tui_widgets import Feedback, live_ui_owner


def imported_draft(opened, path):
    settings_transfer.inspect(opened)
    draft = copy.deepcopy(DEFAULT_SETTINGS)
    draft.update(copy.deepcopy(opened.settings))
    draft.update(profile=opened.inputs['profile']['path'], reused_profile=copy.deepcopy(opened.inputs['profile']),
                 workspace_parent='', workspace='', name='', _frozen_inputs=copy.deepcopy(opened.inputs),
                 _settings_archive={'path': str(path), 'sha256': opened.digest, 'settings': copy.deepcopy(opened.settings)},
                 _import_requirements=copy.deepcopy(opened.requirements),
                 extra_skills=copy.deepcopy(opened.inputs['extra_skills']),
                 website_groups=copy.deepcopy(opened.inputs['website_groups']),
                 model_providers=copy.deepcopy(opened.inputs['model_providers']))
    draft['options'] = options(draft['options'])
    draft['editor'] = editor_settings.validate(draft['editor'])
    draft['extra_folders'] = [dict(row, source='') for row in opened.requirements.get('extra_folders', [])]
    hosted = draft.pop('hosted_connections', {})
    draft['_hosted_changes'] = {name: dict(value, provider=name) for name, value in hosted.items()}
    ids, _ = connector_settings.parse_cli_grants(draft.pop('connectors', []))
    review = draft.pop('connector_review', {})
    draft.update(connector_ids=ids, connector_operations=review.get('operations', {}),
                 _connector_routes=review.get('routes', {}),
                 _connector_instructions=review.get('agent_instructions', {}))
    return draft


class SettingsTransfer(ModalScreen):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = '''
    SettingsTransfer { align: center middle; background: #000000 70%; }
    SettingsTransfer #settings-transfer-box { width: 78; max-width: 95%; height: auto; max-height: 95%; padding: 1 2; border: solid $accent; background: $panel; }
    SettingsTransfer #settings-transfer-fields { height: auto; max-height: 65vh; }
    SettingsTransfer Static { height: auto; }
    SettingsTransfer .dialog-actions { height: auto; margin: 1 0 0 0; align-horizontal: right; }
    SettingsTransfer Button { height: 1; min-height: 1; padding: 0 2; margin: 0 0 0 1; border: none; }
    SettingsTransfer #settings-transfer-help { margin: 0 0 1 0; }
    SettingsTransfer #settings-transfer-error { margin: 1 0 0 0; }
    '''

    def __init__(self, name=None, *, path='', error=''):
        super().__init__()
        self.sandbox_name = name
        self.path = path or (str(Path.home() / (name + '-settings.zip')) if name else '')
        self.error = error
        self.request = None
        self.pending_import = None

    def compose(self):
        with Vertical(id='settings-transfer-box'):
            yield Label(('Export settings · ' + self.sandbox_name) if self.sandbox_name else 'Import settings', classes='title')
            with VerticalScroll(id='settings-transfer-fields', classes='spaced-form-fields'):
                if self.sandbox_name:
                    yield Static('Exports the applied container profile and saved settings.', classes='section-intro')
                with Vertical(classes='setting'):
                    yield Label('Save as' if self.sandbox_name else 'Settings file')
                    yield PathField('settings-transfer-path', self.path,
                                    title='Save settings' if self.sandbox_name else 'Choose settings file',
                                    mode='save' if self.sandbox_name else 'file', file_extensions=['.zip'])
                yield Button('More information…', id='settings-transfer-help')
                yield Feedback(self.error, id='settings-transfer-error', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='settings-transfer-cancel')
                yield Button('Export settings' if self.sandbox_name else 'Continue', id='settings-transfer-go', variant='primary')

    def on_mount(self):
        self.query_one('#settings-transfer-path', Input).focus()

    @on(Input.Submitted, '#settings-transfer-path')
    def submit_path(self, event):
        event.stop()
        self.query_one('#settings-transfer-go', Button).press()

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'settings-transfer-cancel':
            self.action_cancel()
        elif event.button.id == 'settings-transfer-help':
            from .sandbox_tui import FactoryUpdateDetails
            self.app.push_screen(FactoryUpdateDetails('Sharing sandbox settings',
                'The file includes applied container profile, service definitions, skills and saved settings. '
                'Project files, chats, service data, sign-ins and saved credentials are not included.\n\n'
                'Profile files are included as written, including any credentials you placed in those files. '
                'Packages installed only in the running container and unapplied container profile edits are not included.\n\n'
                'Import creates an independent sandbox. Choose its workspace and local connections in the normal creation review. '
                'The sender’s editable profile folder is not attached. Select your model after connecting its provider.'))
        elif event.button.id == 'settings-transfer-go' and self.request is None:
            try:
                value = self.query_one('#settings-transfer-path', Input).value.strip()
                if not value:
                    raise ValueError('Choose a settings ZIP file to import.' if not self.sandbox_name else 'Choose a filename for the settings export.')
                path = host_platform.resolve_path(value)
            except (OSError, ValueError) as error:
                self.show_error(str(error))
                return
            if self.sandbox_name:
                app, name = self.app, self.sandbox_name
                self.dismiss()
                def export(log):
                    result = app.service.export_settings(name, path)
                    log('Settings exported to ' + str(path))
                    for notice in result['notices']:
                        log(notice)
                    return result
                app.start_task(name, 'Export settings · ' + name, export, working='Exporting applied settings',
                               success_message=lambda result: '\n'.join(['Settings exported to ' + str(path),
                                                                        *result['notices']]),
                               on_failure=lambda error: app.push_screen(SettingsTransfer(name, path=str(path), error=error)))
            else:
                self.request = object()
                self.query_one('#settings-transfer-go', Button).disabled = True
                self.query_one('#settings-transfer-go', Button).label = 'Reading…'
                self.query_one('#settings-transfer-fields').disabled = True
                self.load(self.request, path)

    def show_error(self, error):
        feedback = self.query_one('#settings-transfer-error', Feedback)
        feedback.update(error)
        self.call_after_refresh(feedback.scroll_visible, animate=False)

    @work(thread=True, exit_on_error=False)
    def load(self, request, path):
        app = self.app
        opened = None
        try:
            opened = settings_archive.open_settings(path)
            draft = imported_draft(opened, path)
        except Exception as error:
            if opened:
                opened.close()
            opened, draft, message = None, None, str(error)
        else:
            message = ''
        if not app.is_running:
            if opened:
                opened.close()
            return
        try:
            app.call_from_thread(self.loaded, request, opened, draft, message)
        except RuntimeError:
            if opened:
                opened.close()
            if app.is_running:
                raise

    def loaded(self, request, opened, draft, error):
        if not live_ui_owner(self) or request is not self.request:
            if opened:
                opened.close()
            return
        self.request = None
        if error:
            self.query_one('#settings-transfer-go', Button).disabled = False
            self.query_one('#settings-transfer-go', Button).label = 'Continue'
            self.query_one('#settings-transfer-fields').disabled = False
            self.show_error(error)
            return
        self.pending_import = (opened, draft)
        self.continue_import()

    def continue_import(self):
        if self.pending_import is None or not live_ui_owner(self) or not self.is_active:
            return
        from .sandbox_tui import NewSandbox
        opened, draft = self.pending_import
        self.pending_import = None
        app = self.app
        self.dismiss()
        app.push_screen(NewSandbox(draft, imported=opened))

    def on_screen_resume(self):
        self.continue_import()

    def on_unmount(self):
        self.request = None
        if self.pending_import:
            opened, _ = self.pending_import
            self.pending_import = None
            opened.close()

    def action_cancel(self):
        self.request = None
        self.dismiss()
