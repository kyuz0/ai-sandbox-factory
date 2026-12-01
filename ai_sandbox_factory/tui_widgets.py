"""Shared terminal controls."""
from contextvars import copy_context
from typing import TypeVar

from textual.await_complete import AwaitComplete
from textual.content import Content
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widgets._collapsible import Collapsible as TextualCollapsible, CollapsibleTitle
from rich.table import Table
from rich.text import Text
from textual.widgets import Checkbox as TextualCheckbox, Input, Select, Static, TextArea


def live_ui_owner(owner):
    """A queued update may run while a popped screen still has attached children."""
    return (owner.is_attached and owner.is_running and owner.app.is_running
            and owner.screen in owner.app.screen_stack and owner.screen.is_running)


def active_ui_owner(owner):
    """Navigation and new actions belong to the currently visible screen."""
    return live_ui_owner(owner) and owner.screen.is_active


def live_event_control(owner, control):
    """Ignore queued events from controls removed with an older view."""
    return (live_ui_owner(owner) and control.is_attached and control.is_running
            and control.screen is owner.screen and owner in control.ancestors)


Choice = TypeVar('Choice')


class ChoiceDialog(ModalScreen[Choice]):
    """Hand a synchronous decision to its caller before another screen can open."""

    def __init__(self, *, on_choice=None, **kwargs):
        super().__init__(**kwargs)
        self.on_choice = on_choice
        # Textual assigns a newly opened dialog's result to the current message
        # pump. Keep the caller as its owner after this dialog has been popped.
        self._caller_context = copy_context()

    def dismiss(self, result=None):
        if not live_ui_owner(self) or not self.is_active:
            return AwaitComplete.nothing()
        popped = super().dismiss(result)
        if self.on_choice is not None and result is not None:
            self._caller_context.run(self.on_choice, result)
        return popped


class ChoiceMenu(ChoiceDialog[Choice]):
    def current_option(self, event):
        choices, index = event.option_list, event.option_index
        return (live_ui_owner(self) and self.is_active and choices.is_attached and choices.screen is self
                and 0 <= index < choices.option_count and choices.get_option_at_index(index) is event.option)


class EntryDialog(ModalScreen):
    """Start at the first available field after the dialog configures its controls."""

    def on_mount(self):
        if not live_ui_owner(self):
            return
        for field in self.focus_chain:
            if isinstance(field, (Input, Select, TextArea)):
                self.set_focus(field)
                break


class Checkbox(TextualCheckbox):
    """Distinguish both states by shape, including in monochrome terminals."""
    @property
    def _button(self):
        return Content('[✓]' if self.value else '[ ]').stylize(self.get_visual_style('toggle--button'))


class Feedback(Static):
    """Validation feedback occupies space only while there is a message."""

    def __init__(self, content='', **kwargs):
        super().__init__(content, **kwargs)
        self.add_class('error')
        self.display = bool(content)

    def update(self, content=''):
        super().update(content)
        self.display = bool(content)


class Details(Static):
    """Read-only facts with distinct labels and literal, unstyled values."""

    def __init__(self, rows, **kwargs):
        kwargs['markup'] = False
        super().__init__('', **kwargs)
        self.set_rows(rows)

    def set_rows(self, rows):
        content = Text()
        for label, value in rows:
            if content:
                content.append('\n')
            content.append(str(label) + ': ', style='bold')
            content.append(str(value))
        self.update(content)


class Command(Static):
    """A literal command, visually separate from explanatory prose."""

    def __init__(self, command, **kwargs):
        kwargs['markup'] = False
        super().__init__(command, **kwargs)
        self.add_class('command-text')


class Bullet(Horizontal):
    """Keep wrapped list text aligned after its marker."""
    DEFAULT_CSS = """
    Bullet { height: auto; width: 1fr; }
    Bullet > .bullet-marker { width: 2; height: auto; }
    Bullet > .bullet-text { width: 1fr; height: auto; }
    """

    def __init__(self, text, **kwargs):
        super().__init__(**kwargs)
        self.text = text

    def compose(self):
        yield Static('•', classes='bullet-marker', markup=False)
        yield Static(self.text, classes='bullet-text', markup=False)


class WrappingCollapsibleTitle(CollapsibleTitle):
    """Wrap the label independently from the disclosure marker."""
    DEFAULT_CSS = "WrappingCollapsibleTitle { width: 1fr; }"

    def _update_label(self):
        row = Table.grid(padding=0)
        row.add_column(width=2, no_wrap=True)
        row.add_column(ratio=1)
        row.add_row(self.collapsed_symbol if self.collapsed else self.expanded_symbol, Text(self.label.plain, overflow="fold"))
        self.update(row)


class WrappingCollapsible(TextualCollapsible):
    """A normal collapsible whose long summary keeps its hanging indent."""
    def __init__(self, *children, **kwargs):
        super().__init__(*children, **kwargs)
        title = self._title
        self._title = WrappingCollapsibleTitle(label=title.label, collapsed=self.collapsed,
            collapsed_symbol=title.collapsed_symbol, expanded_symbol=title.expanded_symbol)
