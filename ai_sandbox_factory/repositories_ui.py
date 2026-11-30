"""Repository choices and private token setup within SSH & Git."""
import asyncio
import subprocess

from textual import on, work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Collapsible, Input, Label, Markdown, Select, Static

from . import repositories
from .tui_widgets import Checkbox, Details, EntryDialog, Feedback


def error_text(error, secret=None):
    from .cli_support import redact
    from .model_providers import diagnostic
    detail = str(error)
    if isinstance(error, subprocess.CalledProcessError):
        detail += '\n' + diagnostic(error.stderr or error.stdout)
    return diagnostic(redact(detail), secret)


class RepositoryDialog(EntryDialog):
    DEFAULT_CSS = """
    RepositoryDialog { align: center middle; background: #000000 70%; }
    RepositoryDialog > Vertical { width: 78; max-width: 95%; height: 30; max-height: 95%; padding: 1 2; background: $panel; border: solid $primary; }
    RepositoryDialog VerticalScroll { height: 1fr; scrollbar-size-vertical: 1; }
    """

    def on_mount(self):
        super().on_mount()
        self.call_after_refresh(self.query_one(VerticalScroll).scroll_home, animate=False)


class RepositoryHelp(RepositoryDialog):
    BINDINGS = [('escape', 'back', 'Back')]

    def compose(self):
        with Vertical():
            yield Label('Repository access', classes='title')
            with VerticalScroll():
                yield Markdown(repositories.help_text())
            with Horizontal(classes='dialog-actions'):
                yield Button('Back', id='repository-help-back')

    @on(Button.Pressed, '#repository-help-back')
    def action_back(self):
        self.dismiss()


class RepositoryChoice(RepositoryDialog):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = 'RepositoryChoice #repository-prefix { max-width: 28; }'

    def __init__(self, row=None):
        super().__init__()
        self.row = row or {}

    def compose(self):
        with Vertical():
            yield Label('Edit repository' if self.row else 'Add repository', classes='title')
            with VerticalScroll(classes='spaced-form-fields'):
                with Vertical(classes='setting'):
                    yield Label('Repository URL')
                    yield Input(self.row.get('url', ''), placeholder='https://github.com/owner/project', id='repository-https-url')
                    yield Feedback('', id='repository-url-error', markup=False)
                with Vertical(classes='setting', id='repository-service-setting'):
                    yield Label('Hosting service')
                    yield Select(repositories.SERVICES, value=self.row.get('forge', Select.NULL), id='repository-service')
                with Vertical(classes='setting'):
                    yield Label('Access')
                    yield Select(repositories.ACCESS, value=self.row.get('mode', 'contribute'), allow_blank=False, id='repository-access')
                    yield Static("Your Git host’s rules decide which branches this token can change.", id='repository-branch-rules', classes='setting-help')
                with Collapsible(title='Advanced', collapsed=True):
                    with Vertical(classes='setting'):
                        yield Label('Branch prefix for agent instructions')
                        yield Input(self.row.get('branch_prefix', repositories.DEFAULT_PREFIX), id='repository-prefix')
                    with Vertical(classes='setting'):
                        yield Checkbox('Create and update issues', value=self.row.get('issues', False), id='repository-issues')
                with Vertical(classes='setting'):
                    yield Button('More information…', id='repository-more')
                yield Feedback('', id='repository-choice-error', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='repository-choice-cancel')
                yield Button('Save', id='repository-choice-save', variant='primary')

    def on_mount(self):
        super().on_mount()
        self.sync()

    @on(Input.Changed, '#repository-https-url')
    @on(Select.Changed, '#repository-access')
    def sync(self):
        from urllib.parse import urlsplit
        value = self.query_one('#repository-https-url', Input).value
        try:
            host = urlsplit(value.strip()).hostname
        except ValueError:
            host = None
        known = {'github.com': 'github', 'gitlab.com': 'gitlab'}.get((host or '').lower())
        self.query_one('#repository-service-setting').display = bool(host) and known is None
        if known:
            self.query_one('#repository-service', Select).value = known
        writing = self.query_one('#repository-access', Select).value == 'contribute'
        self.query_one('#repository-branch-rules').display = writing
        self.query_one('#repository-issues', Checkbox).display = writing
        if not writing:
            self.query_one('#repository-issues', Checkbox).value = False

    @on(Button.Pressed, '#repository-more')
    def more(self):
        self.app.push_screen(RepositoryHelp())

    @on(Button.Pressed, '#repository-choice-cancel')
    def action_cancel(self):
        self.dismiss(None)

    @on(Button.Pressed, '#repository-choice-save')
    def save(self):
        url = self.query_one('#repository-https-url', Input)
        forge = self.query_one('#repository-service', Select).value
        forge = None if forge is Select.NULL else forge
        feedback = self.query_one('#repository-url-error', Feedback)
        feedback.update('')
        try:
            repositories.project_url(url.value, forge)
        except ValueError as error:
            feedback.update(str(error))
            url.focus()
            self.call_after_refresh(url.parent.scroll_visible, animate=False)
            return
        try:
            row, = repositories.settings([{'url': self.query_one('#repository-https-url', Input).value,
                'forge': forge,
                'mode': self.query_one('#repository-access', Select).value,
                'branch_prefix': self.query_one('#repository-prefix', Input).value,
                'issues': self.query_one('#repository-issues', Checkbox).value}])
        except (OSError, ValueError) as error:
            feedback = self.query_one('#repository-choice-error', Feedback)
            feedback.update(str(error))
            self.call_after_refresh(feedback.scroll_visible, animate=False)
            return
        self.dismiss(row)


class RepositoryToken(RepositoryDialog):
    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, config, row, saved=False):
        super().__init__()
        self.config, self.row, self.saved = config, row, saved

    def compose(self):
        with Vertical():
            yield Label('Repository token', classes='title')
            with VerticalScroll(classes='spaced-form-fields'):
                yield Details([('Repository', self.row['url'])], classes='setting')
                with Vertical(classes='setting'):
                    yield Label('Access token')
                    yield Input(password=True, id='repository-token-value')
                with Vertical(classes='setting'):
                    yield Button('More information…', id='repository-token-help')
                with Vertical(classes='setting'):
                    button = Button('Forget token…', id='repository-token-forget')
                    button.display = self.saved is True
                    yield button
                yield Feedback('', id='repository-token-error', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='repository-token-cancel')
                yield Button('Save token', id='repository-token-save', variant='primary')

    def on_mount(self):
        super().on_mount()
        if self.saved is None:
            self.check_saved()

    @work(exit_on_error=False)
    async def check_saved(self):
        try:
            tokens = await asyncio.to_thread(self.app.service.repository_tokens, self.config['name'])
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if self.is_attached:
                self.query_one('#repository-token-error', Feedback).update(error_text(error))
        else:
            if self.is_attached:
                self.saved = repositories.identifier(self.row) in tokens
                self.query_one('#repository-token-forget', Button).display = self.saved

    @on(Button.Pressed, '#repository-token-help')
    def help(self):
        self.app.push_screen(RepositoryHelp())

    @on(Button.Pressed, '#repository-token-cancel')
    def action_cancel(self):
        self.dismiss(None)

    @on(Button.Pressed, '#repository-token-save')
    @on(Button.Pressed, '#repository-token-forget')
    def submit(self, event):
        event.stop()
        forget = event.button.id == 'repository-token-forget'
        if forget:
            from .sandbox_tui import Confirm
            self.app.push_screen(Confirm('Forget the saved token for ' + self.row['url'] + '?\n'
                                         'Repository access stops until you set up another token.', 'Forget token', confirm_by_default=False),
                                 lambda yes: self.store(True) if yes and self.is_attached else None)
        else:
            self.store(False)

    @work(exit_on_error=False)
    async def store(self, forget):
        service = self.app.service
        self.query_one('#repository-token-error', Feedback).update('')
        value = self.query_one('#repository-token-value', Input).value
        for button in self.query(Button):
            button.disabled = True
        try:
            await asyncio.to_thread(service.repository_token, self.config['name'], self.row, value, forget=forget)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if self.is_attached:
                feedback = self.query_one('#repository-token-error', Feedback)
                feedback.update(error_text(error, value))
                self.call_after_refresh(feedback.scroll_visible, animate=False)
                for button in self.query(Button):
                    button.disabled = False
        else:
            if self.is_attached:
                self.dismiss(True)


class RepositoryFields(Vertical):
    DEFAULT_CSS = '''
    RepositoryFields { height: auto; }
    RepositoryFields #repository-list { height: auto; }
    RepositoryFields .repository-entry { height: auto; margin: 0 0 1 0; }
    RepositoryFields .repository-entry Static { height: auto; }
    RepositoryFields .repository-actions { height: auto; }
    RepositoryFields Button { width: auto; padding: 0 2; }
    RepositoryFields .repository-actions Button { margin: 0 1 0 0; }
    '''

    def __init__(self, config, *, state=None):
        super().__init__()
        self.config, self.state = config, state
        self.rows = repositories.settings(config.get('repositories'))
        self.tokens = None
        self.private_volume = False
        self.load_generation = 0
        self.checking = bool(state)

    def compose(self):
        yield Label('Git repositories', classes='section-heading')
        with Vertical(id='repository-list'):
            yield from self.entries()
        with Horizontal(classes='repository-actions setting'):
            yield Button('Add repository…', id='repository-add')
            yield Button('More information…', id='repository-fields-help')
        yield Feedback('', id='repository-fields-error', markup=False)

    def entries(self):
        for row in self.rows:
            identifier = repositories.identifier(row)
            access = dict((value, title) for title, value in repositories.ACCESS)[row['mode']]
            facts = [('Repository', row['url']), ('Access', access)]
            if self.state:
                facts.append(('Token', ('Saved' if identifier in self.tokens else 'Needed') if self.tokens is not None else 'Checking…' if self.checking else 'Not checked'))
            actions = [Button('Edit…', name='edit:' + identifier)]
            if self.state and any(repositories.identifier(saved) == identifier for saved in self.config.get('repositories', [])):
                actions.append(Button('Token…', name='token:' + identifier))
            actions.append(Button('Remove', name='remove:' + identifier))
            yield Vertical(Details(facts, classes='setting'), Horizontal(*actions, classes='repository-actions'), classes='repository-entry')
        if self.state and self.private_volume:
            yield Button('Saved tokens…', id='repository-saved-tokens')

    def on_mount(self):
        if self.state:
            self.load_tokens()

    @work(exit_on_error=False)
    async def load_tokens(self):
        self.load_generation += 1
        generation = self.load_generation
        try:
            status = await asyncio.to_thread(self.app.service.repository_token_status, self.config['name'])
            exists, tokens = status['volume'], status['tokens']
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if self.is_attached and generation == self.load_generation:
                self.checking = False
                self.query_one('#repository-fields-error', Feedback).update(error_text(error))
                await self.refresh_entries()
        else:
            if self.is_attached and generation == self.load_generation:
                self.checking = False
                self.private_volume, self.tokens = exists, tokens
                await self.refresh_entries()

    async def refresh_entries(self):
        listing = self.query_one('#repository-list', Vertical)
        await listing.remove_children()
        await listing.mount(*self.entries())

    @on(Button.Pressed)
    async def pressed(self, event):
        if event.button.id in ('repository-fields-help',):
            event.stop()
            self.app.push_screen(RepositoryHelp())
            return
        if event.button.id == 'repository-add':
            event.stop()
            self.app.push_screen(RepositoryChoice(), self.add)
            return
        if event.button.id == 'repository-saved-tokens':
            event.stop()
            self.app.push_screen(SavedRepositoryTokens(self.config), lambda _: self.load_tokens() if self.is_attached else None)
            return
        if not event.button.name or ':' not in event.button.name:
            return
        action, identifier = event.button.name.split(':', 1)
        row = next((row for row in self.rows if repositories.identifier(row) == identifier), None)
        if row is None:
            return
        event.stop()
        if action == 'token':
            self.app.push_screen(RepositoryToken(self.config, row, identifier in self.tokens if self.tokens is not None else None),
                                 lambda _: self.load_tokens() if self.is_attached else None)
        elif action == 'edit':
            self.app.push_screen(RepositoryChoice(row), lambda value: self.replace(identifier, value) if value is not None else None)
        elif action == 'remove':
            from .sandbox_tui import Confirm
            message = 'Remove this repository connection?\n' + row['url']
            if self.state:
                message += '\nThe saved token is kept. Use Saved tokens… to forget it.'
            self.app.push_screen(Confirm(message, 'Remove connection', confirm_by_default=False), lambda yes: self.replace(identifier, None) if yes else None)

    async def add(self, value):
        if not value or not self.is_attached:
            return
        self.query_one('#repository-fields-error', Feedback).update('')
        try:
            self.rows = repositories.settings([*self.rows, value])
        except ValueError as error:
            self.query_one('#repository-fields-error', Feedback).update(error_text(error))
            return
        await self.refresh_entries()

    async def replace(self, identifier, value):
        if not self.is_attached or value is None and identifier not in {repositories.identifier(row) for row in self.rows}:
            return
        # Cancelled edits leave the row unchanged; removal calls this with None explicitly.
        self.query_one('#repository-fields-error', Feedback).update('')
        rows = [value if repositories.identifier(row) == identifier else row for row in self.rows]
        try:
            self.rows = repositories.settings([row for row in rows if row is not None])
        except ValueError as error:
            self.query_one('#repository-fields-error', Feedback).update(error_text(error))
            return
        await self.refresh_entries()

    def collect(self):
        return repositories.settings(self.rows)


class SavedRepositoryTokens(RepositoryDialog):
    BINDINGS = [('escape', 'back', 'Back')]

    def __init__(self, config):
        super().__init__()
        self.config = config
        self.load_generation = 0

    def compose(self):
        with Vertical():
            yield Label('Saved repository tokens', classes='title')
            yield Feedback('', id='saved-repository-token-error', markup=False)
            with VerticalScroll(id='saved-repository-tokens', classes='spaced-form-fields'):
                yield Static('Loading…')
            with Horizontal(classes='dialog-actions'):
                yield Button('Back', id='saved-repository-back')

    def on_mount(self):
        self.load()

    @work(exit_on_error=False)
    async def load(self):
        self.load_generation += 1
        generation = self.load_generation
        try:
            tokens = await asyncio.to_thread(self.app.service.repository_tokens, self.config['name'])
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if self.is_attached and generation == self.load_generation:
                self.query_one('#saved-repository-token-error', Feedback).update(error_text(error))
            return
        if not self.is_attached or generation != self.load_generation:
            return
        self.query_one('#saved-repository-token-error', Feedback).update('')
        listing = self.query_one('#saved-repository-tokens', VerticalScroll)
        await listing.remove_children()
        if not self.is_attached or generation != self.load_generation:
            return
        if not tokens:
            await listing.mount(Static('No repository tokens are saved.'))
        self.tokens = tokens
        for identifier, row in tokens.items():
            await listing.mount(Vertical(Details([('Repository', row['url']), ('Saved', row['saved_at'])], classes='setting'),
                                Button('Forget token…', name=identifier), classes='setting'))

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'saved-repository-back':
            self.action_back()
        elif event.button.name:
            from .sandbox_tui import Confirm
            identifier = event.button.name
            self.app.push_screen(Confirm('Forget the saved token for ' + self.tokens[identifier]['url'] + '?\nRepository access using it will stop.', 'Forget token', confirm_by_default=False),
                                 lambda yes: self.forget(identifier) if yes and self.is_attached else None)

    @work(exit_on_error=False)
    async def forget(self, identifier):
        for button in self.query(Button):
            button.disabled = True
        try:
            await asyncio.to_thread(self.app.service.repository_tokens, self.config['name'], forget=identifier)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if self.is_attached:
                self.query_one('#saved-repository-token-error', Feedback).update(error_text(error))
        else:
            if self.is_attached:
                self.load()
        finally:
            if self.is_attached:
                for button in self.query(Button):
                    button.disabled = False

    def action_back(self):
        self.dismiss()
