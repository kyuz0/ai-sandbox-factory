"""Network comparison shared by the guided and advanced terminal forms."""
from rich.table import Table
from textual.widgets import Static

from .settings_catalog import NETWORK_COMPARISON
from .tui_widgets import WrappingCollapsible


def comparison():
    table = Table(box=None, expand=True, padding=(0, 1), pad_edge=False, collapse_padding=True)
    table.add_column('Main sandbox', style='bold', overflow='fold')
    for mode in NETWORK_COMPARISON['modes']:
        table.add_column(mode['label'], overflow='fold')
    for row in NETWORK_COMPARISON['rows']:
        table.add_row(*row)
    return WrappingCollapsible(Static(table), Static(NETWORK_COMPARISON['note'], classes='setting-help'),
                               title='Compare network modes', classes='network-comparison', collapsed=True)
