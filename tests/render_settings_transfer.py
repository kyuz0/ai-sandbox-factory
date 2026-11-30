"""Render import/export settings and recipient bindings with synthetic packages."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Input, Select
from ai_sandbox_factory import host_platform, settings_archive
from ai_sandbox_factory.aws_ui import AWSAccessDialog
from ai_sandbox_factory import connectors
from ai_sandbox_factory.connector_dialogs import ExternalConnectorDialog
from ai_sandbox_factory.folders_ui import FolderFields
from ai_sandbox_factory.sandbox_tui import Cockpit, NewSandbox, SettingsMenu
from ai_sandbox_factory.settings_transfer_ui import SettingsTransfer, imported_draft
from test_settings_transfer_ui import fixture
from test_tui import FakeService
from tui_geometry import check_input_layout, check_dropdown_layout, check_checkbox_alignment


async def capture(output, size):
    with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
        root = Path(temporary)
        with patch.dict(os.environ, SANDBOX_REGISTRY_DIR=str(root / 'library')):
            path = fixture(root, legacy_search=True)
            app = Cockpit(root / 'state', FakeService([]))
            async with app.run_test(size=size) as pilot:
                await app.workers.wait_for_complete()
                async def shot(name):
                    await pilot.pause()
                    await pilot.wait_for_scheduled_animations()
                    await pilot.pause()
                    check_input_layout(app.screen)
                    check_dropdown_layout(app.screen)
                    check_checkbox_alignment(app.screen)
                    for button in app.screen.query(Button):
                        if button.display and button.region.height:
                            assert button.region.height == 1, (name, button.id, button.region)
                    (output / f'{name}-{size[0]}x{size[1]}.svg').write_text(app.export_screenshot())
                await shot('sharing-dashboard')
                page = SettingsTransfer(path='/home/example/shared settings/project-settings.zip')
                await app.push_screen(page)
                await shot('sharing-import')
                page.show_error('Cannot read settings file /home/example/shared settings/project-settings.zip: file does not exist. Choose the exported ZIP file and try again.')
                await shot('sharing-import-error')
                page.query_one('#settings-transfer-help', Button).press()
                await shot('sharing-help')
                await pilot.press('escape')
                await pilot.press('escape')
                await app.push_screen(SettingsTransfer('example', path='/home/example/project-settings.zip'))
                await shot('sharing-export')
                await pilot.press('escape')
                opened = settings_archive.open_settings(path)
                draft = imported_draft(opened, path)
                await app.push_screen(SettingsMenu('example', draft, 'browser'))
                await shot('sharing-settings-menu')
                await pilot.press('escape')
                page = NewSandbox(draft, imported=opened)
                await app.push_screen(page)
                workspace = root / 'project'
                workspace.mkdir()
                page.query_one('#workspace', Input).value = str(workspace)
                page.query_one('#name', Input).value = 'project-copy'
                await shot('sharing-workspace')
                page.query_one('#continue', Button).press()
                await shot('sharing-review')
                review = app.screen
                review.query_one('#configure-document-search', Button).press()
                await shot('sharing-document-search')
                app.screen.query_one('#knowledge-embedding', Select).value = 'off'
                await shot('sharing-document-search-chosen')
                app.screen.query_one('#save-document-search', Button).press()
                await pilot.pause()
                fields = review.query_one(FolderFields)
                for parent in fields.ancestors:
                    if isinstance(parent, Collapsible):
                        parent.collapsed = False
                fields.scroll_visible(top=True, animate=False)
                await shot('sharing-folders')
                reports = root / 'reports'
                reports.mkdir()
                fields.query_one('#folder-add', Button).press()
                await pilot.pause()
                app.screen.query_one('#folder-source', Input).value = str(reports)
                await shot('sharing-folder-name')
                with patch.object(host_platform, 'is_wsl', return_value=True), \
                        patch.object(host_platform.subprocess, 'check_output', return_value=str(reports)) as convert:
                    source = app.screen.query_one('#folder-source', Input)
                    source.focus()
                    source.value = r'C:\data\reports'
                    await shot('sharing-folder-windows-typing')
                    convert.assert_not_called()
                    await pilot.press('tab')
                    await shot('sharing-folder-windows-preview')
                    app.screen.query_one('#folder-save', Button).press()
                    await pilot.pause()
                assert [row['name'] for row in fields.rows] == ['reports', 'reports-2']
                fields.scroll_visible(top=True, animate=False)
                await shot('sharing-folder-added')
                await app.push_screen(AWSAccessDialog(draft['aws_access'], sandbox_only=True))
                await shot('sharing-aws')
                await pilot.press('escape')
                await pilot.press('escape')
                await pilot.press('escape')
                raw = json.loads((Path(__file__).resolve().parents[1] / 'examples/connectors/build-status/connector.json').read_text())
                with patch.object(connectors, 'has_token', return_value=False):
                    await app.push_screen(ExternalConnectorDialog(connectors._parse(raw, raw['id']),
                                                                 enabled=True, draft=True, imported=True))
                    await app.workers.wait_for_complete()
                    for _ in range(10):
                        if app.focused.id == 'connector-token-setup':
                            break
                        await pilot.press('tab')
                    assert app.focused.id == 'connector-token-setup'
                    await shot('sharing-connector-setup')
                    assert await pilot.click('#connector-token-setup')
                    await shot('sharing-connector-token')
                    await pilot.press('escape')
                    await pilot.press('escape')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('--monochrome', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.monochrome:
        os.environ['NO_COLOR'] = '1'
    else:
        os.environ.pop('NO_COLOR', None)
    for size in ((80, 24), (120, 40), (220, 50)):
        asyncio.run(capture(args.output, size))
