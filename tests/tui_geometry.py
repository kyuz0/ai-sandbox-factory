"""Layout checks for the controls in rendered Factory screens."""
import asyncio
from textual.app import App
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Input, Label, Select

from ai_sandbox_factory.sandbox_tui import Cockpit


class StyledApp(App):
    CSS = Cockpit.CSS


async def settle_scroll(pilot, owner, scroller):
    """Finish an owner's queued reveal, its form scroll and scheduled animation."""
    settled = asyncio.Event()
    owner.call_after_refresh(scroller.call_after_refresh, settled.set)
    await asyncio.wait_for(settled.wait(), timeout=12)
    await pilot.wait_for_scheduled_animations()


async def settle_capture(pilot, screen):
    """Capture after section reveals, their queued scrolls and animations finish."""
    from textual.widgets import Collapsible
    from textual.containers import VerticalScroll

    await pilot.pause()
    for section in screen.query(Collapsible):
        scroller = next((parent for parent in section.ancestors
                         if isinstance(parent, VerticalScroll)), screen)
        await settle_scroll(pilot, section, scroller)
    await settle_scroll(pilot, screen, screen)


def check_table_layout(screen):
    for table in screen.query(DataTable):
        if not table.region.width or not all(node.display and node.visible for node in (table, *table.ancestors)):
            continue
        if table.show_header and table.header_height != 2:
            raise AssertionError(f'#{table.id} needs one header line followed by one blank line')
        if any(row.height != 2 for row in table.ordered_rows):
            raise AssertionError(f'#{table.id} needs one data line and one gap per entry')
        for y in range(table.content_size.height):
            in_header = table.show_header and y < table.header_height
            virtual_y = y if in_header else y + table.scroll_offset.y
            if virtual_y % 2:
                line = table.render_line(y)
                if line.text.strip() or any(segment.style and segment.style.meta for segment in line):
                    raise AssertionError(f'#{table.id} line {y} must be a blank, inactive gap')


def check_dropdown_layout(screen):
    for field in screen.query(Select):
        if not field.region.width or not all(widget.display and widget.visible for widget in (field, *field.ancestors)):
            continue
        face = field.query_one('SelectCurrent')
        label = face.query_one('#label')
        if (field.region.height, face.content_region.height, label.region.height) != (1, 1, 1):
            raise AssertionError(f'{type(screen).__name__} #{field.id} should display its selection in one row')


def check_checkbox_alignment(screen):
    for checkbox in screen.query('.form > Checkbox, .setting > Checkbox'):
        if isinstance(checkbox.parent, Horizontal) or not checkbox.region.width:
            continue
        if not all(widget.display and widget.visible for widget in (checkbox, *checkbox.ancestors)):
            continue
        if checkbox.region.x != checkbox.parent.content_region.x:
            raise AssertionError(f'{type(screen).__name__} #{checkbox.id} should line up with its form group')


def check_input_layout(screen):
    checked = []
    for field in screen.query(Input):
        if not all(widget.display and widget.visible for widget in (field, *field.ancestors)) or not field.region.width:
            continue
        name = f'{type(screen).__name__} #{field.id}'
        if field.region.height != 1 or field.content_region.height != 1:
            raise AssertionError(f'{name} must show a single row of text: {field.region}, content {field.content_region}')
        anchor = field
        if isinstance(field.parent, Horizontal):
            anchor = field.parent
            for action in anchor.children:
                if isinstance(action, Button) and action.display and action.region.width:
                    if (action.region.y, action.region.height) != (field.region.y, 1):
                        raise AssertionError(f'{name} and {action.id} should be on the same row: {field.region}, {action.region}')
        siblings = [child for child in anchor.parent.children if child.display and child.region.width]
        index = siblings.index(anchor)
        if index and isinstance(label := siblings[index - 1], Label):
            gap = field.region.y - label.region.bottom
            if gap != 1 or label.region.x != field.region.x:
                raise AssertionError(f'{name} should start one row below its label at the same column: {label.region}, {field.region}')
        checked.append(field.id)
    return checked
