"""Render repository connection and token forms using synthetic settings."""
import argparse
import asyncio
import os
import subprocess
from pathlib import Path
import tempfile
from unittest.mock import patch

from textual.containers import VerticalScroll
from textual.widgets import Button, Collapsible, Input, Select
from ai_sandbox_factory.repositories_ui import RepositoryChoice, RepositoryFields, RepositoryHelp, RepositoryToken, SavedRepositoryTokens
from ai_sandbox_factory.repository_ui import CreateSSHDialog
from ai_sandbox_factory.sandbox_tui import Cockpit, SSHScreen
from test_repositories_ui import SIZES, record
from test_tui import FakeService
from tui_geometry import settle_capture, check_checkbox_alignment, check_dropdown_layout, check_input_layout


async def capture(output, size):
    with tempfile.TemporaryDirectory() as temporary, patch('ai_sandbox_factory.updates.available_update', return_value=None):
        row = record()
        service = FakeService([row])
        service.repository_tokens = lambda name: {'synthetic-id': {'url':'https://github.com/example/previous-project','saved_at':'2026-11-30T10:00:00+00:00'}}
        app = Cockpit(Path(temporary), service)
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            async def shot(name):
                await settle_capture(pilot, app.screen)
                await pilot.pause()
                check_input_layout(app.screen)
                check_dropdown_layout(app.screen)
                check_checkbox_alignment(app.screen)
                for button in app.screen.query('.dialog-actions Button'):
                    if not button.display:
                        assert not button.region.height, (name,button.id,button.region)
                        continue
                    assert button.region.height == 1, (name, button.id, button.region)
                    assert app.screen.region.contains_region(button.region) and button.parent.parent.content_region.contains_region(button.region), (name, button.id, button.region)
                for fields in app.screen.query(RepositoryFields):
                    add = fields.query_one('#repository-add', Button)
                    help = fields.query_one('#repository-fields-help', Button)
                    assert help.region.x - add.region.right == 1, (name,add.region,help.region)
                if name == 'repository-error':
                    url = app.screen.query_one('#repository-https-url', Input)
                    error = app.screen.query_one('#repository-url-error')
                    viewport = app.screen.query_one(VerticalScroll).content_region
                    assert viewport.contains_region(url.region) and viewport.contains_region(error.region), (url.region,error.region,viewport)
                    assert app.focused is url
                (output / f'{name}-{size[0]}x{size[1]}.svg').write_text(app.export_screenshot())
            for name, screen in [('repository-create', CreateSSHDialog(row['config'], 'SSH & Git')),
                                 ('repository-settings', SSHScreen(row)),
                                 ('repository-add', RepositoryChoice()),
                                 ('repository-token', RepositoryToken(row['config'], row['config']['repositories'][0], True)),
                                 ('repository-saved-tokens', SavedRepositoryTokens(row['config'])),
                                 ('repository-help', RepositoryHelp())]:
                await app.push_screen(screen)
                await app.workers.wait_for_complete()
                await shot(name)
                if name == 'repository-saved-tokens':
                    saved = service.repository_tokens
                    def unavailable(name):
                        raise ValueError('Could not inspect the saved repository tokens: fixture volume unavailable. Retry after checking the engine.')
                    service.repository_tokens = unavailable
                    await screen.load().wait()
                    await shot('repository-saved-tokens-error')
                    service.repository_tokens = saved
                    await screen.load().wait()
                    await shot('repository-saved-tokens-retried')
                if name == 'repository-token':
                    def failure(*args, **kwargs):
                        raise subprocess.CalledProcessError(22,['podman','exec','fixture'],stderr='Fixture disk full; synthetic-ui-secret')
                    service.repository_token = failure
                    screen.query_one('#repository-token-value',Input).value = 'synthetic-ui-secret'
                    screen.query_one('#repository-token-save',Button).press()
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await shot('repository-token-error')
                if name == 'repository-add':
                    screen.query_one('#repository-https-url', Input).value = 'https://code.example.com/team/project'
                    screen.query_one('#repository-service', Select).value = 'gitlab'
                    screen.query_one(Collapsible).collapsed = False
                    await shot('repository-advanced')
                    screen.query_one('#repository-https-url', Input).value = 'https://github.com/owner'
                    await pilot.pause()
                    screen.query_one('#repository-choice-save', Button).press()
                    await pilot.pause()
                    assert app.screen is screen, 'An invalid repository URL must keep its dialog open'
                    await shot('repository-error')
                await app.pop_screen()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--monochrome', action='store_true')
    args = parser.parse_args()
    if args.monochrome:
        os.environ['NO_COLOR'] = '1'
    else:
        os.environ.pop('NO_COLOR', None)
    os.environ['TEXTUAL_COLOR_SYSTEM'] = 'truecolor'
    args.output.mkdir(parents=True, exist_ok=True)
    for size in SIZES:
        asyncio.run(capture(args.output, size))
