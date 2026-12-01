"""Select a reviewer from the models available inside this Pi sandbox."""
import asyncio
import subprocess

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .hosted_models import PROVIDERS
from .tui_widgets import Checkbox, ChoiceMenu, active_ui_owner, live_event_control, live_ui_owner


class ReviewerPicker(ChoiceMenu):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = """
    ReviewerPicker { align: center middle; }
    ReviewerPicker > Vertical { width: 76; max-width: 96%; height: 26; max-height: 96%;
        padding: 1 2; background: #34383d; border: solid #f2b544; }
    ReviewerPicker .review-fields { height: 1fr; }
    ReviewerPicker OptionList { height: 1fr; min-height: 1; }
    ReviewerPicker .setting { height: auto; }
    """

    def __init__(self, models, current, *, on_choice=None):
        super().__init__(on_choice=on_choice)
        self.models = models
        self.current = current
        self.rendered_filter = None
        ids = sorted({m['provider'] for m in models})
        self.providers = [(PROVIDERS.get(p, p), p) for p in ids]
        self.provider = current.partition('/')[0] if current.partition('/')[0] in ids else ids[0]

    def compose(self):
        with Vertical():
            yield Label('Select a model for approvals', classes='title')
            with Vertical(classes='review-fields'):
                with Vertical(classes='setting'):
                    yield Label('Provider')
                    yield Select(self.providers, value=self.provider, allow_blank=False, id='review-provider')
                with Vertical(classes='setting'):
                    yield Label('Search models')
                    yield Input(id='review-search')
                yield OptionList(id='review-results')
                yield Static('No matching models.', id='review-empty')
            with Horizontal(classes='buttons dialog-actions'):
                yield Button('Cancel', id='review-cancel')
                yield Button('Use for approvals', id='review-use', variant='primary')

    def on_mount(self):
        if not live_ui_owner(self):
            return
        if self.current != 'current' or len(self.providers) == 1:
            self.query_one(Input).focus()
        else:
            self.query_one(Select).focus()

    @on(Select.Changed, '#review-provider')
    def provider_changed(self, event):
        if not live_event_control(self, event.select) or event.select.value != event.value:
            return
        self.query_one(Input).value = ''
        self.filter_models()

    def current_filter(self):
        return self.query_one(Select).value, self.query_one(Input).value.casefold()

    @on(Input.Changed)
    def filter_models(self):
        if not live_ui_owner(self):
            return
        self.rendered_filter = self.current_filter()
        provider, query = self.rendered_filter
        models = [m for m in self.models if m['provider'] == provider and
                  query in (m['id'] + ' ' + m['name']).casefold()]
        results = self.query_one(OptionList)
        results.clear_options()
        results.add_options([Option(Text(m['id']), id=m['provider'] + '/' + m['id']) for m in models])
        if models:
            results.highlighted = next((i for i, m in enumerate(models)
                                        if provider + '/' + m['id'] == self.current), 0)
        results.display = bool(models)
        self.query_one('#review-empty').display = not models
        self.query_one('#review-use', Button).disabled = not models

    @on(OptionList.OptionSelected, '#review-results')
    def use_highlighted_model(self, event):
        if self.current_option(event) and self.current_filter() == self.rendered_filter:
            self.dismiss(event.option.id)

    def action_cancel(self):
        self.dismiss(None)

    @on(Input.Submitted, '#review-search')
    def confirm_search(self):
        if not active_ui_owner(self) or self.current_filter() != self.rendered_filter:
            return
        results = self.query_one(OptionList)
        if results.highlighted is not None:
            self.dismiss(results.get_option_at_index(results.highlighted).id)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'review-cancel':
            self.action_cancel()
        else:
            self.confirm_search()


class ReviewerFields(Vertical):
    DEFAULT_CSS = """
    ReviewerFields { height: auto; }
    ReviewerFields #review-selection { height: auto; padding-left: 2; }
    ReviewerFields #review-selection Button { width: auto; }
    ReviewerFields #review-status, ReviewerFields #review-reopen { padding-left: 2; }
    """

    def __init__(self, name, selected, *, save_on_choice=False):
        super().__init__(classes='setting')
        self.sandbox_name = name
        self.save_on_choice = save_on_choice
        self.selected = selected
        self.original = selected
        self.save_request = None
        self.models = []
        self.status = ''
        self.save_error = ''

    def compose(self):
        yield Checkbox('Use current model for approvals', value=self.selected == 'current',
                       disabled=self.selected == 'current', id='review-current')
        if self.save_on_choice:
            yield Static('Pi uses your chat model by default. Your choice here is saved immediately.',
                         classes='setting-help checkbox-help')
        with Vertical(id='review-selection'):
            yield Static('', id='review-selected', markup=False)
            yield Button('Select model…', id='review-choose', disabled=True)
        yield Static('', id='review-status', classes='setting-help', markup=False)
        yield Static('Reopen Pi to use this choice.', id='review-reopen', classes='setting-help')

    def on_mount(self):
        if live_ui_owner(self):
            self.update_controls()

    def update_controls(self):
        current = self.selected == 'current'
        check = self.query_one(Checkbox)
        with check.prevent(Checkbox.Changed):
            check.value = current
        check.disabled = current and len(self.models) < 2
        self.query_one('#review-selection').display = not current
        provider, _, model = self.selected.partition('/')
        self.query_one('#review-selected', Static).update(f'{PROVIDERS.get(provider, provider)} · {model}')
        self.query_one('#review-choose', Button).disabled = not self.models
        status = self.query_one('#review-status', Static)
        status.update(self.save_error or self.status)
        status.display = bool(self.save_error or self.status)
        self.query_one('#review-reopen').display = not self.save_on_choice and self.selected != self.original

    @work(exclusive=True, group='review-models')
    async def load(self):
        if not live_ui_owner(self):
            return
        if not self.sandbox_name:
            self.status = 'Pi can list available models once the sandbox is running. You can also choose one later in Settings → Approvals & sandbox.'
        else:
            self.status = 'Loading available models…'
            self.update_controls()
            try:
                models = await asyncio.to_thread(self.app.service.approval_models, self.sandbox_name)
                if not live_ui_owner(self):
                    return
                self.models = models
                refs = {m['provider'] + '/' + m['id'] for m in self.models}
                if self.selected != 'current' and self.selected not in refs:
                    self.status = ('The selected model is unavailable. Choose another model or use the current model.'
                                   if refs else 'The selected model is unavailable. Use the current model or connect its provider.')
                elif len(refs) < 2:
                    self.status = 'Connect another model in Model Providers to choose a different reviewer.'
                else:
                    self.status = ''
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                if not live_ui_owner(self):
                    return
                self.models = []
                self.status = str(error)
        self.update_controls()

    def select_model(self, model):
        if not active_ui_owner(self):
            return
        if self.save_on_choice and model is not None and model != self.selected:
            app, name = self.app, self.sandbox_name
            self.update_controls()
            request = object()
            def save(log):
                app.service.save_approval_model(name, model, log)
                log('Approval model saved: ' + model)
                return model
            def saved(value):
                if live_ui_owner(self) and self.save_request is request:
                    self.save_request = None
                    self.selected = value
                    self.save_error = ''
                    self.status = ''
                    self.update_controls()
            def failed(error):
                if live_ui_owner(self) and self.save_request is request:
                    self.save_request = None
                    self.save_error = error
                    self.update_controls()
            def completed(job):
                if job.result == 'Complete':
                    saved(job.value)
                elif job.result == 'Failed':
                    failed(job.error)
            previous = self.save_request
            self.save_request = request
            job = app.start_task(name, 'Save approval model', save, working='Saving approval model',
                                 on_success=saved, followup_label='Return to approval settings',
                                 on_failure=failed, failure_label='Review approval model error', on_complete=completed)
            if job is None:
                self.save_request = previous
            return
        if model is not None:
            self.selected = model
            self.status = ''
        self.update_controls()

    def choose(self):
        if active_ui_owner(self) and self.models:
            self.update_controls()
            self.app.push_screen(ReviewerPicker(self.models, self.selected, on_choice=self.select_model))

    @on(Checkbox.Changed, '#review-current')
    def changed(self, event):
        event.stop()
        if not live_event_control(self, event.checkbox) or event.value != event.checkbox.value:
            return
        if not self.screen.is_active:
            self.update_controls()
        elif event.value:
            self.select_model('current')
        elif len(self.models) >= 2:
            self.choose()

    @on(Button.Pressed, '#review-choose')
    def open_picker(self, event):
        event.stop()
        self.choose()
