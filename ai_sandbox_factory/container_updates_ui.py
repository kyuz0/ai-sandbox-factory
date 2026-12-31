"""Concise review of the same container update plan used by the CLI."""
import asyncio
import secrets

from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Header, Input, Label, OptionList, Static

from . import cli_recipes, container_batch, manager_jobs
from .container_updates import STATUS, labels
from .tui_widgets import Bullet, Details


class ContainerUpdates(Screen):
    BINDINGS = [('escape', 'back', 'Back')]

    def __init__(self, record):
        super().__init__()
        self.add_class('bounded-form')
        self.record = record
        self.plan = record.get('updates') or {'status': 'unknown', 'reason': 'Refresh the sandbox list to check its container versions.'}

    def compose(self):
        yield Header()
        yield Label('Container updates · ' + self.record['name'], classes='title focused-settings-title')
        with VerticalScroll(classes='form spaced-form-fields'):
            with Vertical(classes='setting'):
                yield Details([('Updates', STATUS[self.plan['status']] or 'Up to date')])
                if self.plan.get('notice'):
                    yield Static(self.plan['notice'], markup=False)
                if self.plan['status'] == 'available':
                    yield Details([('Containers to update', labels(self.plan))])
                    if self.plan.get('reason'):
                        yield Static(self.plan['reason'], markup=False)
                    elif self.plan.get('unknown'):
                        yield Details([('Cannot compare', ', '.join(self.plan['unknown']))])
                    for effect in self.plan['effects']:
                        yield Bullet(effect)
                    yield Static('A stopped sandbox stays stopped. An open browser editor keeps its address.', classes='setting-help')
                elif self.plan.get('reason'):
                    yield Static(self.plan['reason'], markup=False)
            yield Button('More information…', id='container-updates-help')
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='container-updates-back')
            if self.plan['status'] == 'available':
                yield Button('Update containers', id='container-updates-apply', variant='primary')
        yield Footer()

    def on_mount(self):
        self.query_one('#container-updates-apply' if self.plan['status'] == 'available' else '#container-updates-back', Button).focus()

    @on(Button.Pressed, '#container-updates-back')
    def action_back(self):
        self.app.pop_screen()

    @on(Button.Pressed, '#container-updates-help')
    def help(self):
        from .sandbox_tui import FactoryUpdateDetails
        self.app.push_screen(FactoryUpdateDetails('About container updates',
            'Factory compares the versions applied to this sandbox with the recipes and tested images in your installed Factory version. '
            'Upgrade Factory to receive newer tested versions. Checking does not download images.\n\n'
            'Prebuilt images are downloaded by their tested digest. Local builds use the same installed recipes. '
            'Only containers used by this sandbox are checked.\n\n'
            'Custom and editable profiles are maintained by their owner. You manage their software, service updates and rebuilds. '
            'Factory still manages its credential containers and network controls.'))

    @on(Button.Pressed, '#container-updates-apply')
    def apply(self):
        app, name, plan = self.app, self.record['name'], self.plan
        app.pop_screen()
        command = ['update-containers', name, '--revision', plan['revision']]
        recipe = cli_recipes.Recipe('Update containers', (cli_recipes.Step(tuple(command)),), str(app.state_root))
        app.start_settings_job(name, 'Update containers · ' + name,
            lambda log, update: app.service.run_update(command, log, update),
            cooperative=True, success_message='Containers updated.', cli_recipe=recipe)


class FactoryUpdates(Screen):
    """Review all saved sandboxes independently of the dashboard search."""
    BINDINGS = [('escape', 'back', 'Back'), ('space', 'toggle', 'Include')]
    CSS = """
    FactoryUpdates .batch-bar { height: auto; margin: 0 1 1 1; }
    FactoryUpdates .batch-bar Button { height: 1; width: auto; margin-right: 1; }
    FactoryUpdates #batch-search { width: 1fr; height: 1; margin: 0 1 0 0; }
    FactoryUpdates #batch-apply { width: 49; }
    FactoryUpdates #batch-status { height: auto; margin: 0 1 1 1; }
    FactoryUpdates #batch-list { height: 1fr; margin: 0 1; }
    """

    def __init__(self):
        super().__init__()
        self.review = None
        self.selected = set()
        self.visible_names = []
        self.poll_failed = False
        self.job = None
        self.submission = None

    def compose(self):
        yield Header()
        yield Label('Factory-managed containers · All sandboxes', classes='title')
        with Horizontal(classes='batch-bar'):
            yield Button('Back', id='batch-back')
            yield Button('Update Factory containers', id='batch-apply', disabled=True, variant='primary')
        yield Static('Checking all sandboxes…', id='batch-status', markup=False)
        with Horizontal(id='batch-tools', classes='batch-bar'):
            yield Input(placeholder='Filter sandboxes', compact=True, id='batch-search')
            yield Button('Select all', id='batch-all')
            yield Button('Clear all', id='batch-clear')
            yield Button('Show details', id='batch-details')
        yield OptionList(id='batch-list')
        yield Footer()

    def on_mount(self):
        self.manager = container_batch.Application(self.app.state_root)
        self.run_worker(self.load())

    def on_unmount(self):
        self.manager.close()

    def action_back(self):
        self.app.pop_screen()
        self.app.refresh_inventory()

    async def load(self, *, fresh=False):
        self.job = self.review = self.submission = None
        self.poll_failed = False
        self.cancelling = False
        self.query_one('#batch-apply', Button).disabled = True
        self.query_one('#batch-tools').display = False
        self.query_one('#batch-list', OptionList).clear_options()
        self.query_one('#batch-status', Static).update('Checking all sandboxes…')
        try:
            if not fresh:
                jobs = await asyncio.to_thread(self.manager.store.list, 'jobs')
                active = next((j for j in jobs if j.get('kind') == container_batch.KIND
                               and j['status'] not in manager_jobs.TERMINAL), None)
                if not self.is_mounted:
                    return
                if active:
                    current = await asyncio.to_thread(manager_jobs.observe, self.manager.store, active['id'])
                    return await self.follow(current)
            self.review = await asyncio.to_thread(container_batch.preview, self.manager, 'terminal')
            if not self.is_mounted:
                return
            self.selected = set(self.review['selected'])
            self.show_details = False
            self.query_one('#batch-search', Input).value = ''
            self.redraw_list()
            self.query_one('#batch-list').focus()
        except Exception as error:
            self.failure(error)

    def failure(self, error):
        if not self.is_mounted:
            return
        if isinstance(error, manager_jobs.ReviewRefused) and not self.job:
            self.review = self.submission = None
            self.query_one('#batch-tools').display = False
            self.query_one('#batch-list', OptionList).clear_options()
        self.cancelling = False
        self.poll_failed = self.job is not None
        self.query_one('#batch-status', Static).update(str(error))
        button = self.query_one('#batch-apply', Button)
        button.display = True
        button.label = 'Check job again' if self.submission or self.job else 'Review again'
        button.disabled = False

    def redraw_list(self):
        if not self.review or self.submission:
            return
        count = len(self.selected)
        button = self.query_one('#batch-apply', Button)
        button.label = f'Update Factory containers in {count} sandbox' + ('' if count == 1 else 'es')
        button.disabled = not count
        button.display = bool(self.review['selected'])
        items = self.review['items']
        primary = [i for i in items if i['status'] == 'available' or i.get('attention')]
        extra = len(primary) < len(items) or any(i.get('workspace_update') for i in primary)
        rows = items if self.show_details else primary
        search = self.query_one('#batch-search', Input)
        search.display = len(rows) > 10
        query = search.value.casefold() if search.display else ''
        multiple = len(self.review['selected']) > 1
        self.query_one('#batch-tools').display = extra or multiple or search.display
        details = self.query_one('#batch-details', Button)
        details.display = extra
        details.label = 'Hide details' if self.show_details else 'Show details'
        for control in ('#batch-all', '#batch-clear'):
            self.query_one(control).display = multiple
        listing = self.query_one('#batch-list', OptionList)
        position = listing.highlighted or 0
        listing.clear_options()
        self.visible_names = []
        effects = {}
        for item in sorted(rows, key=lambda i: (i['status'] != 'available', not i.get('attention'))):
            name = item['name']
            mark = '[x]' if name in self.selected else '[ ]' if item['status'] == 'available' else '–'
            if name in self.selected:
                effects.update(dict.fromkeys(item['effects']))
            notes = item['notes'] if self.show_details or item.get('attention') else []
            lines = [f"{mark} {name} · {item['state']} · {item['profile']}", labels(item), *notes]
            text = '\n    '.join(filter(None, lines))
            if query in text.casefold():
                self.visible_names.append(name)
                listing.add_option(Text(text))
        listing.highlighted = min(position, len(self.visible_names) - 1) if self.visible_names else None
        summary = f"{len(self.visible_names)} shown · {count} selected in total. " if query else ''
        scope = ('Only the listed containers change. Stopped sandboxes stay stopped.'
                 if self.review['selected'] else 'No Factory container updates available.')
        self.query_one('#batch-status', Static).update(summary + scope + ('\n' + ' '.join(effects) if effects else ''))

    @on(Input.Changed, '#batch-search')
    def search(self):
        self.redraw_list()

    @on(OptionList.OptionSelected)
    def action_toggle(self):
        listing = self.query_one('#batch-list', OptionList)
        if self.review and not self.submission and listing.has_focus and listing.highlighted is not None:
            name = self.visible_names[listing.highlighted]
            if name in self.review['selected']:
                self.selected.symmetric_difference_update({name})
                self.redraw_list()

    @on(Button.Pressed)
    def clicked(self, event):
        event.stop()
        action = event.button.id
        if action == 'batch-back':
            return self.action_back()
        if action == 'batch-apply':
            event.button.disabled = True
            self.run_worker(self.submit())
        elif self.review and action == 'batch-details':
            self.show_details = not self.show_details
            self.redraw_list()
        elif self.review and action in ('batch-all', 'batch-clear'):
            self.selected = set(self.review['selected']) if action == 'batch-all' else set()
            self.redraw_list()

    async def submit(self):
        try:
            if self.job:
                if self.job['status'] in manager_jobs.TERMINAL:
                    return await self.load(fresh=True)
                if self.poll_failed:
                    job = await asyncio.to_thread(manager_jobs.observe, self.manager.store, self.job['id'])
                    return await self.follow(job)
                self.cancelling = True
                await asyncio.to_thread(container_batch.cancel, self.manager.store, self.job['id'])
                if self.is_mounted and self.job and self.job['status'] not in manager_jobs.TERMINAL:
                    self.query_one('#batch-status', Static).update('Cancelling remaining updates…')
                return
            if not self.review:
                return await self.load()
            if not self.submission:
                self.submission = dict(review=self.review['revision'], invocation=secrets.token_hex(16),
                                       selected=sorted(self.selected))
            self.query_one('#batch-tools').display = False
            job = await asyncio.to_thread(container_batch.apply, self.manager, self.submission, 'terminal')
            await self.follow(job)
        except Exception as error:
            self.failure(error)

    async def follow(self, job):
        while self.is_mounted:
            self.poll_failed = False
            cancelling = job.get('cancel_requested') or self.cancelling
            self.job = job
            done = job['status'] in manager_jobs.TERMINAL
            button = self.query_one('#batch-apply', Button)
            button.display = True
            button.label = 'Review remaining' if done else 'Cancel remaining updates'
            button.disabled = not done and bool(cancelling)
            message = job.get('error') or (job['completion'] if done else 'Updating one sandbox at a time…')
            if cancelling and not done:
                message = (job.get('progress') or {}).get('label') or 'Cancelling remaining updates…'
            self.query_one('#batch-status', Static).update(message)
            listing = self.query_one('#batch-list', OptionList)
            position = listing.highlighted or 0
            listing.clear_options()
            for step in job['steps']:
                listing.add_option(Text(f"{step['label']} · {step['status']} {step.get('error', '')}"))
            if job['steps']:
                listing.highlighted = min(position, len(job['steps'])-1)
            if done:
                return
            await asyncio.sleep(.5)
            if not self.is_mounted:
                return
            job = await asyncio.to_thread(manager_jobs.observe, self.manager.store, job['id'])
