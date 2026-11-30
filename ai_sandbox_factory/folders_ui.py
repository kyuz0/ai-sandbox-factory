"""Folder controls shared by creation and sandbox settings."""
import copy
from pathlib import Path

from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Label, Static

from . import folders, host_platform
from .file_browser import PathField
from .tui_widgets import Details, EntryDialog, Checkbox, Feedback


class FolderEditor(EntryDialog):
    DEFAULT_CSS = '''
    FolderEditor { align: center middle; background: #000000 70%; }
    FolderEditor > Vertical { width: 70; max-width: 95%; height: auto; max-height: 95%; padding: 1 2; background: $panel; border: solid $primary; }
    FolderEditor #folder-fields { height: auto; min-height: 5; max-height: 65vh; }
    FolderEditor Static { height: auto; }
    '''
    BINDINGS = [('escape', 'cancel', 'Cancel')]

    def __init__(self, row, rows, workspace, state_root, private_paths=()):
        super().__init__()
        self.row, self.rows, self.workspace, self.state_root = row, rows, workspace, state_root
        self.private_paths = private_paths
        self.resolved_preview = None

    def compose(self):
        with Vertical():
            yield Label('Edit folder' if self.row else 'Add host folder', classes='title')
            with VerticalScroll(id='folder-fields', classes='spaced-form-fields'):
                with Vertical(classes='setting'):
                    yield Label('Folder on your computer')
                    yield PathField('folder-source', (self.row or {}).get('source', ''), title='Choose a host folder',
                                    placeholder='~/Documents/reference')
                with Vertical(classes='setting'):
                    yield Label('Name under /mnt · leave empty to use the folder name')
                    yield Input((self.row or {}).get('name', ''), id='folder-name')
                    yield Static('', id='folder-preview', markup=False, classes='setting-help')
                yield Checkbox('Read-only', value=(self.row or {}).get('read_only', True), id='folder-read-only')
                yield Feedback('', id='folder-error', markup=False)
            with Horizontal(classes='dialog-actions'):
                yield Button('Cancel', id='folder-cancel')
                yield Button('Save folder', id='folder-save', variant='primary')

    def on_mount(self):
        self.preview()

    @on(Input.Changed)
    @on(Input.Blurred, '#folder-source')
    def preview(self):
        field = self.query_one('#folder-source', Input)
        source = field.value.strip()
        name = self.query_one('#folder-name', Input).value.strip()
        if not name:
            preview = self.query_one('#folder-preview', Static)
            if source:
                windows = host_platform.is_wsl() and len(source) > 2 and source[1:3] in (':\\', ':/')
                if windows and field.has_focus and (self.resolved_preview is None or self.resolved_preview[0] != source):
                    preview.update('Leave the path field to preview the Windows folder name.')
                    return
                try:
                    if not windows or self.resolved_preview is None or self.resolved_preview[0] != source:
                        self.resolved_preview = (source, host_platform.resolve_path(source))
                    name = folders.suggested_name(self.resolved_preview[1], self.rows)
                except (ValueError, OSError) as error:
                    preview.update(str(error))
                    return
            else:
                name = '<folder-name>'
        self.query_one('#folder-preview', Static).update('Available in the sandbox at /mnt/' + name)

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id == 'folder-cancel':
            self.dismiss(None)
        elif event.button.id == 'folder-save':
            row = dict(source=self.query_one('#folder-source', Input).value.strip(),
                       name=self.query_one('#folder-name', Input).value.strip(),
                       read_only=self.query_one('#folder-read-only', Checkbox).value)
            try:
                if not row['name']:
                    row['name'] = folders.suggested_name(host_platform.resolve_path(row['source']), self.rows)
                if any(not existing.get('source') and existing['name'] == row['name'] for existing in self.rows):
                    raise ValueError(f'The mount name {row["name"]!r} is already selected for another imported folder. Choose a different name.')
                result = folders.validate([existing for existing in self.rows if existing.get('source')] + [row],
                                          self.workspace, self.state_root, private_paths=self.private_paths)
                self.dismiss(result[-1])
            except (ValueError, OSError) as error:
                feedback = self.query_one('#folder-error', Static)
                feedback.update(str(error))
                self.call_after_refresh(feedback.scroll_visible, animate=False)

    def action_cancel(self):
        self.dismiss(None)


class FolderFields(Vertical):
    DEFAULT_CSS = '''
    FolderFields { height: auto; }
    FolderFields #folder-rows { height: auto; }
    FolderFields .mount-row { height: auto; margin: 1 0 0 0; }
    FolderFields .mount-row Static { height: auto; }
    FolderFields .mount-name { text-style: bold; }
    FolderFields .mount-buttons { height: auto; margin: 1 0 0 0; }
    FolderFields .mount-buttons Button, FolderFields #folder-add { padding: 0 2; }
    '''

    def __init__(self, config, state_root):
        super().__init__(classes='spaced-form-fields')
        self.config, self.state_root = config, state_root
        self.rows = copy.deepcopy(config.get('extra_folders', []))

    def compose(self):
        yield Details([('Main workspace', str(self.config['workspace']) + ' → /workspace')], classes='section-intro', id='main-workspace')
        with Vertical(id='starting-folder-setting', classes='setting'):
            caption = ('Start Pi and VS Code in' if self.config.get('primary_agent', 'pi') == 'pi' else 'Start the coding agent in')
            yield Label(caption + ' · relative to /workspace', id='starting-folder-label')
            yield PathField('working-directory', self.config.get('working_directory', '.'), title='Choose starting folder',
                            root=self.config['workspace'], placeholder='.')
        with Vertical(classes='setting'):
            yield Label('Additional host folders', id='additional-folders-label')
            yield Vertical(id='folder-rows')
            yield Feedback('', id='folder-binding-error', markup=False)
            yield Button('Add folder…', id='folder-add')
            yield Static('Separately mounted filesystems inside an added folder are not included.', markup=False, classes='setting-help')

    async def on_mount(self):
        await self.refresh_rows()

    async def refresh_rows(self):
        self._rows_request = request = object()
        target = self.query_one('#folder-rows', Vertical)
        await target.remove_children()
        if request is not self._rows_request or not self.is_attached:
            return
        widgets = []
        for index, row in enumerate(self.rows):
            label = '/mnt/' + row['name'] + ' · ' + ('read-only' if row['read_only'] else 'read and write')
            widgets.append(Vertical(Static(label, markup=False, classes='mount-name'),
                Static(row.get('source') or 'Choose a folder on this computer.', markup=False, classes='setting-help'),
                Horizontal(Button('Edit' if row.get('source') else 'Choose folder…', id=f'folder-edit-{index}', name=row['name']),
                           Button('Remove', id=f'folder-remove-{index}', name=row['name']), classes='mount-buttons'), classes='mount-row'))
        await target.mount(*widgets)

    @on(Button.Pressed)
    async def pressed(self, event):
        action = event.button.id or ''
        if not action.startswith('folder-'):
            return
        event.stop()
        self.query_one('#folder-binding-error', Feedback).update('')
        if action.startswith(('folder-remove-', 'folder-edit-')):
            index = int(action.rsplit('-', 1)[1])
            if not event.button.is_attached or index >= len(self.rows) or self.rows[index]['name'] != event.button.name:
                return
        if action.startswith('folder-remove-'):
            self.rows.pop(int(action.rsplit('-', 1)[1]))
            await self.refresh_rows()
        elif action == 'folder-add' or action.startswith('folder-edit-'):
            index = None if action == 'folder-add' else int(action.rsplit('-', 1)[1])
            row = None if index is None else self.rows[index]
            others = [r for i, r in enumerate(self.rows) if i != index]
            async def saved(result):
                if result is not None and self.is_attached:
                    if index is None:
                        self.rows.append(result)
                    elif index < len(self.rows) and self.rows[index] is row:
                        self.rows[index] = result
                    else:
                        return
                    await self.refresh_rows()
            self.app.push_screen(FolderEditor(row, others, self.config['workspace'], self.state_root, [self.config.get('pi_config')]), saved)

    def collect(self, private_paths=None):
        pending = next((row for row in self.rows if not row.get('source')), None)
        if pending:
            message = f'Choose a local folder for /mnt/{pending["name"]}, or remove that folder from this sandbox.'
            feedback = self.query_one('#folder-binding-error', Feedback)
            feedback.update(message)
            from textual.widgets import Collapsible
            for parent in self.ancestors:
                if isinstance(parent, Collapsible):
                    parent.collapsed = False
            self.call_after_refresh(feedback.scroll_visible, animate=False)
            raise ValueError(message)
        value = self.query_one('#working-directory', Input).value.strip() or '.'
        if self.config.get('mkdir') and not Path(self.config['workspace']).exists() and value == '.':
            cwd = '.'
        else:
            cwd = folders.working_directory(self.config['workspace'], value)
        return dict(working_directory=cwd, extra_folders=folders.validate(
            self.rows, self.config['workspace'], self.state_root,
            private_paths=private_paths if private_paths is not None else [self.config.get('pi_config')]))
