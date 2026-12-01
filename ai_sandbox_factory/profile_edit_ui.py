"""Create an editable profile copy and review the exact files Factory will apply."""
from pathlib import Path

from pygments.token import Generic
from rich.style import Style
from rich.syntax import ANSISyntaxTheme, Syntax
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, Label, Static

from . import profile_edit
from .profile_edit import consequences
from .file_browser import PathField
from .tui_widgets import Bullet, Details, Feedback


class EditProfile(Screen):
    BINDINGS = [('escape', 'back', 'Back')]

    def __init__(self, record, *, error='', destination=None):
        super().__init__()
        self.add_class('bounded-form', 'profile-edit-flow')
        self.record, self.error = record, error
        self.destination = destination or str(Path.home() / 'sandbox-profiles' / record['name'])

    def compose(self):
        yield Header()
        yield Label(profile_edit.action_label(self.record['config']).removesuffix('…') + ' · ' + self.record['name'],
                    classes='title focused-settings-title')
        with VerticalScroll(classes='form spaced-form-fields'):
            editable = self.record['config'].get(profile_edit.EDIT)
            if editable:
                with Vertical(classes='setting'):
                    yield Label('Editable profile folder')
                    yield Static(editable['path'], markup=False)
                    yield Details([('Inside the sandbox', profile_edit.PATH)], classes='setting-help')
                    if self.record.get('shared_profiles'):
                        yield Details([('Shared with', ', '.join(self.record['shared_profiles']))])
                        yield Static('Applying changes here updates only this sandbox.', classes='setting-help', markup=False)
                yield Static('Ask your coding agent to edit the profile files. Editing files does not update the sandbox.', classes='section-intro')
                yield Static('Choose Review profile changes… to check the files and see what will be applied.', classes='section-intro')
            else:
                yield Static('Create an editable copy of this sandbox’s container profile. The original profile stays unchanged.', classes='section-intro')
                with Vertical(classes='setting'):
                    yield Label('Folder for editable copy')
                    yield PathField('profile-edit-folder', self.destination, title='Choose folder for editable copy')
                    yield Feedback(self.error, id='profile-edit-error', markup=False)
                    yield Static('Choose a new or empty folder on the computer running Factory, outside the project. Your agent will edit it at ' + profile_edit.PATH + '.',
                                 classes='setting-help', markup=False)
                yield Static('Attaching the copy replaces the main agent sandbox. You will review the consequences before continuing.', classes='section-intro')
            if editable:
                yield Feedback(self.error, id='profile-edit-error', markup=False)
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='profile-edit-back')
            yield Button('Review profile changes…' if editable else 'Create editable copy…', id='profile-edit-go', variant='primary')
        yield Footer()

    def on_mount(self):
        self.query_one('#profile-edit-go' if self.record['config'].get(profile_edit.EDIT) else '#profile-edit-folder').focus()

    @on(Button.Pressed, '#profile-edit-back')
    def action_back(self):
        self.app.pop_screen()

    @on(Button.Pressed, '#profile-edit-go')
    def proceed(self):
        app, record = self.app, self.record
        name = record['name']
        if record['config'].get(profile_edit.EDIT):
            app.pop_screen()
            def resume(result):
                app.push_screen(ReviewProfile(record, result))
            app.start_task(name, 'Review profile changes · ' + name,
                           lambda log: app.service.review_profile(name), working='Validating profile files',
                           on_success=resume, followup_label='Review profile changes',
                           on_failure=lambda error: app.push_screen(EditProfile(record, error=error)),
                           failure_label=profile_edit.EDITABLE_PROFILE.removesuffix('…'))
            return
        destination = self.query_one('#profile-edit-folder', Input).value.strip()
        if not destination:
            self.query_one('#profile-edit-error', Feedback).update('Enter a new or empty folder on this computer for the editable profile copy.')
            self.query_one('#profile-edit-folder', Input).focus()
            return
        self.query_one('#profile-edit-error', Feedback).update('')
        from .sandbox_tui import Confirm
        message = f'Create an editable copy of the container profile for {name}?'
        def confirmed(yes):
            if yes:
                app.pop_screen()
                app.start_settings_job(name, 'Create editable profile copy · ' + name,
                    lambda log, update: app.service.run_update(['profile-fork', name, '--directory', destination], log, update),
                    cooperative=True, success_message='Editable profile ready.')
        app.push_screen(Confirm(message, 'Create editable copy', confirm_by_default=True, notes=consequences(record), on_choice=confirmed))


class ReviewProfile(Screen):
    BINDINGS = [('escape', 'back', 'Back')]

    def __init__(self, record, review):
        super().__init__()
        self.add_class('bounded-form', 'profile-edit-flow')
        self.record, self.review = record, review

    def compose(self):
        yield Header()
        yield Label(profile_edit.REVIEW_CHANGES + ' · ' + self.record['name'], classes='title focused-settings-title')
        with VerticalScroll(classes='form'):
            with Vertical(classes='setting'):
                yield Label('Review ID')
                yield Static(self.review['revision'], markup=False)
            with Vertical(classes='setting'):
                yield Label('Editable profile folder')
                yield Static(self.review['folder'], markup=False)
                if self.review.get('shared_with'):
                    yield Details([('Shared with', ', '.join(self.review['shared_with']))])
                    yield Static('Applying these changes updates only this sandbox. Other sandboxes keep their applied profiles until you apply the changes there too.',
                                 classes='setting-help', markup=False)
            if not self.review['changes']:
                yield Static('These files match the profile applied to this sandbox. There are no changes to apply.')
            else:
                with Vertical(classes='setting'):
                    yield Label('Changed files', classes='section-heading')
                    yield Static('Compared with the profile applied to this sandbox.', classes='setting-help')
                    for item in self.review['changes']:
                        yield Bullet(item)
                if self.review['added_services']:
                    with Vertical(classes='setting'):
                        yield Label('New services', classes='section-heading')
                        for name in self.review['added_services']:
                            yield Bullet(name + ' — initializes separate application data')
                for field, title in (('replaced_services', 'Services to replace'), ('removed_services', 'Services to remove')):
                    if self.review.get(field):
                        with Vertical(classes='setting'):
                            yield Label(title, classes='section-heading')
                            for name in self.review[field]:
                                yield Bullet(name)
                if self.review.get('retained_volumes'):
                    with Vertical(classes='setting'):
                        yield Label('Data volumes kept for recovery', classes='section-heading')
                        for name in self.review['retained_volumes']:
                            yield Bullet(name)
                with Vertical(classes='setting'):
                    yield Label('When you apply', classes='section-heading')
                    yield Bullet('Factory builds images first, then prepares services before replacing the main agent sandbox.')
                    for note in consequences(self.record, self.review):
                        yield Bullet(note)
                    yield Bullet('You can cancel preparation. Factory stops the active build or removes newly prepared service resources before reporting cancellation.')
                with Vertical(classes='setting'):
                    yield Label('File changes', classes='section-heading')
                    # Keep normal text contrast when Textual converts colours to greyscale.
                    theme = 'ansi_dark'
                    if self.app.no_color:
                        theme = ANSISyntaxTheme({Generic.Heading:Style(bold=True), Generic.Subheading:Style(bold=True)})
                    yield Static(Syntax(self.review['diff'], 'diff', theme=theme, word_wrap=True), id='profile-edit-diff')
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='profile-review-back')
            yield Button(profile_edit.APPLY_CHANGES, id='profile-review-apply', variant='primary', disabled=not self.review['changes'])
        yield Footer()

    def on_mount(self):
        self.query_one('#profile-review-apply' if self.review['changes'] else '#profile-review-back').focus()

    @on(Button.Pressed, '#profile-review-back')
    def action_back(self):
        self.app.pop_screen()

    @on(Button.Pressed, '#profile-review-apply')
    def apply_changes(self):
        app, name = self.app, self.record['name']
        from .sandbox_tui import Confirm
        def confirmed(yes):
            if yes:
                app.pop_screen()
                app.start_settings_job(name, 'Apply profile changes · ' + name,
                    lambda log, update: app.service.run_update(['profile-apply', name, '--revision', self.review['revision']], log, update),
                    cooperative=True, success_message='Profile changes applied.')
        target=name+' only' if self.review.get('shared_with') else name
        app.push_screen(Confirm(f'Apply the reviewed profile changes to {target}? Factory builds images first, then prepares services before replacing the main agent sandbox.',
                                'Apply profile changes',confirm_by_default=not bool(self.review.get('removed_services')),
                                notes=consequences(self.record, self.review), on_choice=confirmed))
