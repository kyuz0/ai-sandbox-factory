"""Compact GPU selection for creation and Resources settings."""
from textual import on
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Button, Collapsible, Input, Label, Static

from . import gpu_access
from .tui_widgets import Checkbox


class GPUChoices(Vertical):
    class Changed(Message):
        pass

    DEFAULT_CSS = '''
    GPUChoices { height: auto; }
    GPUChoices .gpu-paging { height: auto; margin-top: 1; }
    GPUChoices .gpu-paging Button { width: auto; margin-right: 1; }
    GPUChoices #gpu-search { margin-bottom: 1; }
    GPUChoices .gpu-choice { height: auto; margin-bottom: 1; }
    '''

    def __init__(self, config, *, inventory_result=None):
        super().__init__()
        self.spec = gpu_access.field(config, inventory_result=inventory_result)
        self.chosen = set(self.spec['value'])
        self.page = 0

    def compose(self):
        with Collapsible(title=self.title(), collapsed=True, id='gpu-access'):
            yield Static(self.spec['help'], classes='setting-help section-intro', markup=False)
            yield Label('Select the GPUs this sandbox may use. Clear all to turn access off.')
            if len(self.spec['choices']) > 8:
                yield Input(placeholder='Search GPUs', id='gpu-search')
            for index, (label, identifier) in enumerate(self.spec['choices']):
                yield Checkbox(label, value=identifier in self.chosen, id=f'gpu-choice-{index}', classes='gpu-choice')
            with Horizontal(classes='gpu-paging'):
                yield Button('Select shown', id='gpu-select-shown')
                yield Button('Clear all', id='gpu-clear')
            if len(self.spec['choices']) > 8:
                with Horizontal(classes='gpu-paging'):
                    yield Button('Previous', id='gpu-previous')
                    yield Button('Next', id='gpu-next')
                yield Static('', id='gpu-count')

    def title(self):
        return 'GPU access · ' + (f'{len(self.chosen)} selected' if self.chosen else 'Off')

    def selected(self):
        return sorted(self.chosen)

    def on_mount(self):
        self.show_page()

    def show_page(self):
        text = self.query_one('#gpu-search', Input).value.casefold() if self.query('#gpu-search') else ''
        matches = [i for i, (label, identifier) in enumerate(self.spec['choices'])
                   if text in (label + ' ' + identifier).casefold()]
        self.page = min(self.page, max(0, (len(matches) - 1) // 8))
        visible = set(matches[self.page * 8:(self.page + 1) * 8])
        for i in range(len(self.spec['choices'])):
            self.query_one(f'#gpu-choice-{i}').display = i in visible
        if self.query('#gpu-count'):
            self.query_one('#gpu-count', Static).update(f'{len(matches)} GPUs · {len(self.chosen)} selected')
            self.query_one('#gpu-previous', Button).disabled = self.page == 0
            self.query_one('#gpu-next', Button).disabled = (self.page + 1) * 8 >= len(matches)
        self.query_one('#gpu-select-shown', Button).disabled = not visible

    @on(Input.Changed, '#gpu-search')
    def search(self, event):
        event.stop()
        self.page = 0
        self.show_page()

    @on(Checkbox.Changed)
    def changed(self, event):
        event.stop()
        index = int(event.checkbox.id.removeprefix('gpu-choice-'))
        identifier = self.spec['choices'][index][1]
        if event.value:
            self.chosen.add(identifier)
        else:
            self.chosen.discard(identifier)
        self.query_one('#gpu-access', Collapsible).title = self.title()
        self.show_page()
        self.post_message(self.Changed())

    @on(Button.Pressed)
    def pressed(self, event):
        event.stop()
        if event.button.id in ('gpu-previous', 'gpu-next'):
            self.page += -1 if event.button.id == 'gpu-previous' else 1
            self.show_page()
        elif event.button.id in ('gpu-clear', 'gpu-select-shown'):
            for checkbox in self.query(Checkbox):
                if event.button.id == 'gpu-clear' or checkbox.display:
                    checkbox.value = event.button.id != 'gpu-clear'
