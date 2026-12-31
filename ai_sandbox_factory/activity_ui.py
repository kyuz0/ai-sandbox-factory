"""Terminal views over the same snapshots as the Activity CLI and Web pane."""
import asyncio
from datetime import datetime

from rich.text import Text
from textual import on, work
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, DataTable, Footer, Header, Input, Label, Select, Static

from . import activity_archive, recent_activity
from .settings_requests_ui import SettingsRequest
from .tui_widgets import Details, active_ui_owner, live_ui_owner


def local(value):
    return datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M:%S')


def label(value):
    return value.replace('_', ' ').capitalize()


class ActivityDetails(Screen):
    BINDINGS = [('escape', 'back', 'Back')]

    def __init__(self, title, rows, request=None):
        super().__init__()
        self.heading, self.rows, self.request = title, rows, request

    def compose(self):
        yield Header()
        yield Label(self.heading, classes='title focused-settings-title', markup=False)
        with Horizontal(classes='wizard-actions'):
            yield Button('Back', id='activity-close')
            if self.request:
                yield Button('Review request', id='activity-request')
        with VerticalScroll(classes='form'):
            yield Details(self.rows)
        yield Footer()

    @on(Button.Pressed, '#activity-close')
    def action_back(self):
        self.app.pop_screen()

    @on(Button.Pressed, '#activity-request')
    def open_request(self):
        self.app.push_screen(SettingsRequest({'name': self.request['sandbox']},
                                            request_id=self.request['request_id']))


class RecentActivity(Screen):
    BINDINGS = [('escape', 'back', 'Back'), ('r', 'reload', 'Refresh')]
    DEFAULT_CSS = """
    RecentActivity .activity-line { height: 1; margin: 0 1 1 1; }
    RecentActivity .activity-line Button { width: auto; min-width: 6; margin: 0 1 0 0; padding: 0 1; }
    RecentActivity .activity-line Select, RecentActivity .activity-line Input { width: 1fr; margin: 0 1 0 0; }
    RecentActivity .activity-line Static { width: 1fr; height: 1; }
    RecentActivity .activity-line Label { width: auto; margin: 0 1 0 0; }
    RecentActivity #activity-status { margin: 0 1 1 1; height: auto; max-height: 3; }
    RecentActivity DataTable { height: 1fr; margin: 0 1; }
    """

    def __init__(self, name='', *, listing=False, copy=None):
        super().__init__()
        self.selection, self.listing, self.copy = name, listing, copy
        self.identities = {}
        self.number = 1
        self.rows = []
        self.notes = []
        self.identity = ''
        self.generation = 0

    def compose(self):
        yield Header()
        heading = 'Saved activity' if self.listing else 'Activity'
        if self.copy:
            heading = f"Saved activity · {self.copy['name']} · {local(self.copy['time'])}"
        yield Label(heading, classes='title focused-settings-title', markup=False)
        with Horizontal(classes='activity-line'):
            yield Button('Back', id='activity-back')
            if not self.listing and not self.copy:
                yield Button('Saved', id='activity-saved')
            if self.copy:
                yield Button('Delete saved copy', id='activity-delete', variant='error')
            yield Button('Refresh', id='activity-refresh')
            yield Button('Details', id='activity-details', disabled=True)
            yield Button('Coverage', id='activity-coverage', disabled=True)
        if not self.listing:
            with Horizontal(classes='activity-line'):
                if not self.copy:
                    names = [self.selection] if self.selection else []
                    yield Select([('All sandboxes', ''), *((n,n) for n in names)], value=self.selection,
                                 id='activity-sandbox', compact=True, classes="toolbar-control", allow_blank=False)
                yield Select([('All types',''), *((label(k), k) for k in recent_activity.OUTCOMES)],
                             value='', id='activity-type', compact=True, classes="toolbar-control", allow_blank=False)
                yield Select(self.outcomes(''), value='', id='activity-outcome', compact=True, classes="toolbar-control", allow_blank=False)
        with Horizontal(classes='activity-line'):
            yield Label('Search')
            yield Input(id='activity-search', compact=True, classes="toolbar-control", max_length=512,
                        placeholder='Sandbox name' if self.listing else 'Search activity')
            yield Button('Clear filters', id='activity-clear')
        yield Static('', id='activity-status', markup=False)
        with Horizontal(classes='activity-line'):
            yield Static('', id='activity-count', markup=False)
            yield Button('Previous', id='activity-prev', disabled=True)
            yield Button('Next', id='activity-next', disabled=True)
        yield DataTable(id='activity-rows', cursor_type='row', zebra_stripes=True)
        yield Footer()

    @staticmethod
    def outcomes(kind):
        values = recent_activity.OUTCOMES
        choices = values[kind] if kind else sum(values.values(), ())
        return [('All outcomes', ''), *((label(k), k) for k in choices)]

    def on_mount(self):
        self.query_one('#activity-search', Input).focus()
        self.action_reload()

    def action_back(self):
        self.app.pop_screen()

    @on(Select.Changed)
    def selected(self, event):
        if not isinstance(event.value, str) or event.value != event.select.value:
            return
        if event.select.id == 'activity-type':
            choices = self.outcomes(event.value)
            outcome = self.query_one('#activity-outcome', Select)
            with outcome.prevent(Select.Changed):
                previous = outcome.value
                outcome.set_options(choices)
                outcome.value = previous if previous in {value for _, value in choices} else ''
        elif event.select.id == 'activity-sandbox':
            self.selection = event.value
            self.identity = self.identities.get(self.selection, '')
        self.number = 1
        self.action_reload()

    @on(Input.Changed, '#activity-search')
    def search(self):
        self.number = 1
        self.action_reload()

    def action_reload(self):
        if not live_ui_owner(self):
            return
        self.generation += 1
        self.rows = []
        self.notes = []
        self.query_one(DataTable).clear(columns=True)
        for key in ('details', 'coverage', 'prev', 'next'):
            self.query_one('#activity-' + key, Button).disabled = True
        self.query_one('#activity-count', Static).update('')
        self.query_one('#activity-status', Static).update('Reading activity…')
        self.read(self.generation)

    @work(exclusive=True)
    async def read(self, generation):
        search = self.query_one('#activity-search', Input).value
        if search:
            await asyncio.sleep(.2)
        args = dict(search=search, number=self.number)
        if not self.listing:
            args.update(kind=self.query_one('#activity-type', Select).value,
                        outcome=self.query_one('#activity-outcome', Select).value, name=self.selection,
                        identity=self.identity, saved=self.copy['id'] if self.copy else '')
        reader = activity_archive.listing if self.listing else recent_activity.query
        try:
            data = await asyncio.to_thread(reader, self.app.state_root, **args)
        except recent_activity.ERRORS as error:
            if generation == self.generation and live_ui_owner(self):
                self.query_one('#activity-status', Static).update(str(error))
            return
        if generation != self.generation or not live_ui_owner(self):
            return
        if not self.listing and not self.copy:
            self.identities = data['sandboxes']
            self.identity = self.identities.get(self.selection, '')
            choice = self.query_one('#activity-sandbox', Select)
            with choice.prevent(Select.Changed):
                choice.set_options([('All sandboxes',''), *((n,n) for n in self.identities)])
                choice.value = self.selection
        self.number, self.rows = data['page'], data['rows']
        self.notes = data['errors'] + data.get('notes', [])
        status = []
        if data['errors']:
            status.append('Partial results · See Coverage')
        if not self.listing:
            status.append('Read ' + local(data['read_at']))
            if args['kind'] in ('', 'network'):
                status.append('Direct traffic is not recorded')
                status.append('Network history may have gaps')
                if data.get('last_network'):
                    self.notes.insert(0, 'Last recorded connection ' + local(data['last_network']))
        if data.get('interrupted'):
            status.insert(0, 'Recording interrupted · See Coverage')
        if not self.rows:
            status.append('No matches' if search or args.get('kind') or args.get('outcome') else
                          'No saved copies' if self.listing else 'No activity recorded')
        self.query_one('#activity-status', Static).update(' · '.join(status))
        self.query_one('#activity-count', Static).update(f"{data['total']} matches · Page {self.number}")
        self.query_one('#activity-prev', Button).disabled = self.number == 1
        self.query_one('#activity-next', Button).disabled = self.number * data['page_size'] >= data['total']
        self.query_one('#activity-details', Button).disabled = not self.rows
        self.query_one('#activity-coverage', Button).disabled = not self.notes
        self.draw_rows()

    def draw_rows(self):
        table = self.query_one(DataTable)
        table.clear(columns=True)
        if self.listing:
            table.add_columns('Sandbox', 'Saved', 'Records', 'Size')
            for row in self.rows:
                table.add_row(Text(row['name']), local(row['time']), str(row['count']), f"{row['size']:,} B")
        else:
            table.add_columns('Time', 'Sandbox', 'Type', 'Outcome', 'Target')
            for row in self.rows:
                table.add_row(local(row['time'])[5:16], Text(row['sandbox']), label(row['type']),
                              label(row['outcome']), Text(row['target']))

    @on(DataTable.RowSelected)
    def open_row(self):
        if not self.rows:
            return
        index = self.query_one(DataTable).cursor_row
        if not 0 <= index < len(self.rows):
            return
        row = self.rows[index]
        if self.listing:
            self.app.push_screen(RecentActivity(copy=row), self.copy_closed)
        else:
            fields = [(label(k.replace('_id',' ID')), local(v) if k in ('time','requested','approved') else str(v))
                      for k,v in row.items() if v is not None]
            pending = not self.copy and row['outcome'] == 'pending'
            self.app.push_screen(ActivityDetails('Activity details', fields, row if pending else None))

    def copy_closed(self, removed):
        if removed:
            self.action_reload()

    def delete_copy(self, confirmed):
        if confirmed:
            key = self.copy['id']
            try:
                activity_archive.remove(self.app.state_root, key, key)
            except recent_activity.ERRORS as error:
                self.query_one('#activity-status', Static).update(str(error))
            else:
                self.dismiss(True)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if not active_ui_owner(self):
            return
        action = event.button.id
        if action == 'activity-back':
            self.action_back()
        elif action == 'activity-saved':
            self.app.push_screen(RecentActivity(listing=True))
        elif action == 'activity-delete':
            from .sandbox_tui import Confirm
            self.app.push_screen(Confirm(f"Delete the saved activity for {self.copy['name']} from {local(self.copy['time'])}?",
                                         'Delete saved copy', confirm_by_default=False, on_choice=self.delete_copy))
        elif action == 'activity-details':
            self.open_row()
        elif action == 'activity-coverage':
            self.app.push_screen(ActivityDetails('Coverage', [('Activity', note) for note in self.notes]))
        else:
            if action == 'activity-clear':
                self.number = 1
                self.selection = self.identity = ''
                search = self.query_one(Input)
                with search.prevent(Input.Changed):
                    search.value = ''
                for choice in self.query(Select):
                    with choice.prevent(Select.Changed):
                        if choice.id == 'activity-outcome':
                            choice.set_options(self.outcomes(''))
                        choice.value = ''
            elif action in ('activity-next','activity-prev'):
                self.number += 1 if action == 'activity-next' else -1
            self.action_reload()
