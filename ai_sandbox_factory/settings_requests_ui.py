"""Review the shared host request model without duplicating settings workflows."""
import asyncio

from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Label, Static

from .settings_requests import Requests, presentation
from .tui_widgets import Bullet, Details, Feedback, WrappingCollapsible, active_ui_owner, live_event_control, live_ui_owner


class SettingsRequest(Screen):
    BINDINGS = [('escape', 'back', 'Back')]
    DEFAULT_CSS = '''
    SettingsRequest #request-changes, SettingsRequest #request-effects { height: auto; }
    SettingsRequest .request-heading { text-style: bold; }
    SettingsRequest #request-diagnostic { margin: 0 0 1 0; }
    SettingsRequest #request-refresh { width: auto; padding: 0 2; margin: 0 0 1 0; }
    SettingsRequest #request-setup { width: auto; padding: 0 2; margin: 0 0 1 0; }
    SettingsRequest #request-decision-buttons Button { width: auto; }
    SettingsRequest .request-group { height:auto; margin:0 0 1 0; }
    SettingsRequest .request-group Label { text-style:bold; }
    '''

    def __init__(self, record, *, manager=None, request_id=None):
        super().__init__()
        self.add_class('bounded-form')
        self.record = record
        self.initial_request = request_id
        self.manager = manager
        self.current = None
        self.review = None
        self.busy = False
        self._request_owner = None
        self._request_reading = None

    def compose(self):
        yield Header()
        yield Label('Settings request · ' + self.record['name'], classes='title focused-settings-title')
        with VerticalScroll(classes='form spaced-form-fields'):
            with Vertical(classes='setting'):
                yield Details([('Status', 'Loading request…')], id='request-details')
            with Vertical(classes='setting', id='request-change-block'):
                yield Label('Requested change', classes='request-heading', id='request-change-heading')
                yield Vertical(id='request-changes')
            with Vertical(classes='setting', id='request-effect-block'):
                yield Label('What will happen', classes='request-heading')
                yield Vertical(id='request-effects')
            with WrappingCollapsible(title='More information', collapsed=True, id='request-information'):
                yield Vertical(id='request-information-content')
            with Vertical(classes='setting', id='request-reason-block'):
                yield Label('Agent’s reason', classes='request-heading')
                yield Static('', id='request-reason', markup=False)
            yield Feedback('', id='request-message')
            yield Details([], id='request-results')
            with WrappingCollapsible(title='Diagnostic output', collapsed=True, id='request-diagnostic'):
                yield Static('', id='request-diagnostic-text', markup=False)
            with Vertical(classes='setting', id='request-setup-block'):
                yield Button('Configure Web Search', id='request-setup')
            with Vertical(classes='setting'):
                yield Button('Refresh request', id='request-refresh')
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='request-back')
            with Horizontal(id='request-decision-buttons', classes='data-actions'):
                yield Button('Reject request', id='request-reject')
                yield Button('Approve changes', id='request-approve', variant='primary')
        yield Footer()

    def on_mount(self):
        self.manager = self.manager or Requests(self.app.service)
        self.update_actions()
        self.query_one('#request-back', Button).focus()
        self.load(self.initial_request)
        self.set_interval(1.5, self.poll)

    def on_screen_resume(self):
        if self.current and not self.busy and live_ui_owner(self):
            self.load(self.current.get('id'))

    def update_actions(self):
        pending = bool(self.current and self.current['state'] == 'pending')
        for identifier in ('request-approve', 'request-reject'):
            button = self.query_one('#' + identifier, Button)
            button.display = pending
            button.disabled = self.busy or self._request_reading is not None or (identifier == 'request-approve' and not (self.review or {}).get('ready'))
        approve = self.query_one('#request-approve', Button)
        label = (self.review or {}).get('approve_label', 'Approve changes')
        if str(approve.label) != label:
            approve.label = label
            approve.refresh(layout=True)
        self.query_one('#request-setup', Button).display = bool((self.review or {}).get('setup_section'))
        self.query_one('#request-setup-block').display = bool((self.review or {}).get('setup_section'))
        self.query_one('#request-setup', Button).disabled = self.busy
        self.query_one('#request-refresh', Button).disabled = self.busy or self._request_reading is not None
        for identifier in ('request-change-block', 'request-effect-block', 'request-reason-block', 'request-diagnostic', 'request-information'):
            if self.current is None:
                self.query_one('#' + identifier).display = False

    async def render_result(self, current, reviewed=None, owner=None):
        if not live_ui_owner(self) or (owner is not None and self._request_owner is not owner):
            return
        if (self.current or {}).get('id') != current.get('id'):
            self.query_one('#request-information').collapsed = True
        self.current, self.review = current, None
        self.update_actions()
        self.query_one('#request-details', Details).set_rows([
            ('Request', current.get('label', 'Settings request')), ('Status', current['status_label'])])
        self.query_one('#request-change-heading', Label).update(current.get('change_heading', 'Requested change'))
        information = (reviewed or {}).get('information', [])
        target = self.query_one('#request-information-content', Vertical)
        await target.remove_children()
        if not live_ui_owner(self) or (owner is not None and self._request_owner is not owner):
            return
        if information:
            await target.mount(*(Bullet(line) for line in information))
            if not live_ui_owner(self) or (owner is not None and self._request_owner is not owner):
                return
        self.query_one('#request-information').display = bool(information)
        for identifier, lines in (('request-changes', (reviewed or {}).get('summary', current.get('summary', []))),
                                  ('request-effects', (reviewed or {}).get('notes', []))):
            target = self.query_one('#' + identifier, Vertical)
            await target.remove_children()
            if not live_ui_owner(self) or (owner is not None and self._request_owner is not owner):
                return
            groups = (reviewed or {}).get('groups', current.get('groups')) if identifier == 'request-changes' else None
            if lines or groups:
                children = ([Vertical(Label(group['label'], markup=False), *(Bullet(line) for line in group['summary']),
                                      classes='request-group') for group in groups]
                            if groups else [Bullet(line) for line in lines])
                await target.mount(*children)
                if not live_ui_owner(self) or (owner is not None and self._request_owner is not owner):
                    return
            self.query_one('#request-change-block' if identifier == 'request-changes' else '#request-effect-block').display = bool(lines)
        reason = (reviewed or {}).get('reason', current.get('request', {}).get('reason', ''))
        self.query_one('#request-reason', Static).update(reason)
        outcomes = {'pending':'Not started', 'running':'In progress', 'completed':'Completed', 'failed':'Failed',
                    'uncertain':'Outcome unknown', 'restored':'Restored'}
        self.query_one('#request-results', Details).set_rows([
            (row['label'], outcomes.get(row['status'], row['status'])) for row in current.get('steps', [])])
        self.query_one('#request-results').display = bool(current.get('steps'))
        self.query_one('#request-reason-block').display = bool(reason)
        message = (reviewed or {}).get('message') or current.get('message', '')
        self.query_one('#request-message', Feedback).update(message)
        self.query_one('#request-message').set_class(current['state'] in ('failed', 'interrupted', 'unavailable')
            or bool(reviewed and not reviewed.get('ready')), 'error')
        self.query_one('#request-diagnostic-text', Static).update(current.get('host_error', ''))
        self.query_one('#request-diagnostic').display = bool(current.get('host_error'))
        self.review = reviewed
        self.update_actions()

    @work(exit_on_error=False, group='settings-request-read')
    async def load(self, request_id=None):
        if not live_ui_owner(self) or self.busy or self._request_reading is not None:
            return
        owner = self._request_owner = object()
        self._request_reading = owner
        self.review = None
        self.update_actions()
        try:
            current = await asyncio.to_thread(self.manager.show, self.record['name'], request_id)
            if not live_ui_owner(self) or self._request_owner is not owner:
                return
            await self.render_result(current, owner=owner)
            if not live_ui_owner(self) or self._request_owner is not owner:
                return
            reviewed = (await asyncio.to_thread(self.manager.review, self.record['name'], current['id'])
                        if current['state'] == 'pending' else None)
            await self.render_result(current, reviewed, owner)
        except (OSError, ValueError) as error:
            if live_ui_owner(self) and self._request_owner is owner:
                self.review = None
                if self.current is None:
                    await self.render_result(presentation({'state': 'unavailable'}), owner=owner)
                self.query_one('#request-message', Feedback).update(str(error))
                self.query_one('#request-message').add_class('error')
                self.update_actions()
                if active_ui_owner(self):
                    self.query_one('#request-message').scroll_visible(animate=False)
        finally:
            if self._request_reading is owner:
                self._request_reading = None
                if live_ui_owner(self):
                    self.update_actions()

    def poll(self):
        if not live_ui_owner(self) or self.busy or self._request_reading is not None or not self.current:
            return
        record = next((row for row in self.app.records if row['name'] == self.record['name']), None)
        cached = (record or {}).get('settings_request') or {}
        newer = cached.get('id') and cached['id'] != self.current.get('id')
        self.query_one('#request-refresh', Button).label = 'Review current request' if newer else 'Refresh request'
        if (cached.get('id') == self.current.get('id')
                and cached.get('state') != self.current.get('state')
                and (self.current['state'] == 'pending' or cached.get('state') != 'pending')):
            self.load(self.current.get('id'))

    @on(Button.Pressed, '#request-approve')
    @on(Button.Pressed, '#request-reject')
    def decision(self, event):
        event.stop()
        if (not live_event_control(self, event.button) or not active_ui_owner(self) or self.busy
                or self._request_reading is not None or not self.current):
            return
        approve = event.button.id == 'request-approve'
        if self.current['state'] != 'pending' or (approve and not (self.review or {}).get('ready')):
            return
        self.busy = True
        self._request_owner = owner = object()
        self.query_one('#request-message', Feedback).update('Sending approval…' if approve else 'Rejecting request…')
        self.query_one('#request-message').remove_class('error')
        self.update_actions()
        self.decide(approve, self.current['id'], (self.review or {}).get('review_id'), owner)

    @work(exit_on_error=False, group='settings-request-decision')
    async def decide(self, approve, request_id, review_id, owner):
        app = self.app
        try:
            if approve:
                result = await asyncio.to_thread(self.manager.approve, self.record['name'], review_id)
            else:
                result = await asyncio.to_thread(self.manager.reject, self.record['name'], request_id)
            if app.is_running:
                app.refresh_inventory()
            if live_ui_owner(self) and self._request_owner is owner:
                self.busy = False
                await self.render_result(presentation({**self.current, **result}), owner=owner)
                self.load(request_id)
        except (OSError, ValueError) as error:
            if live_ui_owner(self) and self._request_owner is owner:
                self.busy = False
                self.review = None
                self.query_one('#request-message', Feedback).update(str(error))
                self.query_one('#request-message').add_class('error')
                self.update_actions()
                if active_ui_owner(self):
                    self.query_one('#request-message').scroll_visible(animate=False)

    @on(Button.Pressed, '#request-refresh')
    def refresh_request(self, event):
        if live_event_control(self, event.button) and active_ui_owner(self) and not self.busy:
            self.load()

    @on(Button.Pressed, '#request-setup')
    def setup(self, event):
        if not live_event_control(self, event.button) or not active_ui_owner(self) or self.busy or not self.review:
            return
        try:
            record = {**self.record, 'config': self.app.service.config(self.record['name'])}
            self.app.perform(self.review.get('setup_action', 'network-settings'), record=record)
        except (OSError, ValueError) as error:
            self.query_one('#request-message', Feedback).update(str(error))
            self.query_one('#request-message').add_class('error')
            self.query_one('#request-message').scroll_visible(animate=False)

    @on(Button.Pressed, '#request-back')
    def action_back(self, event=None):
        if active_ui_owner(self) and (event is None or live_event_control(self, event.button)):
            self._request_owner = object()
            self.app.pop_screen()
