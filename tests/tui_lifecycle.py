"""Drive the shipped terminal controls with real disposable Podman sandboxes."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]
from ai_sandbox_factory import browser_editor, editor_settings, sandbox
from ai_sandbox_factory.editor_ui import EditorScreen
from ai_sandbox_factory.sandbox_tui import Cockpit, Confirm, ConfirmWithoutModel, NewSandbox, SettingsForm, SettingsMenu
from ai_sandbox_factory.tui_widgets import Checkbox
from browser_manager_creation import fixture_environment
from tui_geometry import check_dropdown_layout, check_input_layout, check_table_layout, settle_capture
from textual.widgets import Button, DataTable, Input, OptionList


async def check(output):
    output.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='factory-tui-lifecycle-'))
    states, workspace = root / 'state', root / 'project'
    workspace.mkdir()
    marker = workspace / 'keep.txt'
    marker.write_text('Keep this project.\n')
    name = 'tui-lifecycle-' + uuid.uuid4().hex[:10]
    receipt = {'root': str(root), 'state_root': str(states), 'name': name, 'status': 'active'}
    recovery = output / 'fixture-recovery.json'
    recovery.write_text(json.dumps(receipt, indent=2) + '\n')
    checks = []

    def passed(message):
        checks.append(message)
        print('PASS ' + message, flush=True)

    def inside(*args):
        config = json.loads((states / name / 'config.json').read_text())
        result = subprocess.run(['podman', 'exec', sandbox.names(config)[0], *args], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout

    try:
        # Only workstation configuration locations are isolated. Lifecycle,
        # image preparation, workers and browser launching remain production code.
        with patch.dict(os.environ, fixture_environment(root)):
            app = Cockpit(states)
            async with app.run_test(size=(80, 24)) as pilot:
                async def wait_for(predicate, description, timeout=1200):
                    deadline = time.monotonic() + timeout
                    while not predicate():
                        assert time.monotonic() < deadline, description
                        await pilot.pause(.05)

                async def capture(label):
                    await settle_capture(pilot, app.screen)
                    check_dropdown_layout(app.screen)
                    check_input_layout(app.screen)
                    check_table_layout(app.screen)
                    for button in app.screen.query(Button):
                        if button.visible and button.display and button.region.width:
                            assert button.region.height == 1, (button.id, button.region)
                    app.save_screenshot(str(output / (label + '.svg')))

                async def click(selector):
                    control = app.screen.query_one(selector)
                    control.scroll_visible(animate=False)
                    await settle_capture(pilot, app.screen)
                    assert control.region.width and control.region.height
                    assert app.screen.region.contains_region(control.region), (selector, control.region)
                    assert await pilot.click(selector), selector
                    await pilot.pause()

                async def finish_job(previous):
                    await wait_for(lambda: len(app.jobs) > previous, 'Terminal action did not launch its job')
                    job = app.jobs[-1]
                    await wait_for(lambda: job.result is not None, 'Real terminal lifecycle job did not finish')
                    if job.result != 'Complete':
                        lines, position = [], 0
                        while True:
                            chunk, following = job.read(position)
                            lines.extend(chunk)
                            if following == position:
                                break
                            position = following
                        diagnostic = output / f'failed-job-{previous}.log'
                        diagnostic.write_text('\n'.join(lines) + '\n')
                        raise AssertionError((job.title, job.result, job.error, str(diagnostic)))
                    await app.workers.wait_for_complete()
                    if app.screen.query('#job-hide'):
                        await click('#job-hide')
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    return job

                async def action(key):
                    await click('#more')
                    menu = app.screen.query_one('#more-actions', OptionList)
                    actions = app.screen.actions
                    for page, (_, items) in app.screen.pages.items():
                        if any(value == key for _, value in items):
                            menu.highlighted = next(i for i, (_, value) in enumerate(actions) if value == page)
                            menu.focus()
                            await pilot.press('enter')
                            await pilot.pause()
                            actions = items
                            break
                    menu.highlighted = next(i for i, (_, value) in enumerate(actions) if value == key)
                    menu.focus()
                    await pilot.press('enter')
                    await pilot.pause()

                async def open_saved():
                    previous = len(app.jobs)
                    table = app.screen.query_one('#sandboxes', DataTable)
                    columns = list(table.columns)
                    column = next(i for i, key in enumerate(columns) if key.value == 'open')
                    table.move_cursor(row=0, column=column)
                    table.focus()
                    await pilot.press('enter')
                    await finish_job(previous)
                    assert browser_editor.runtime(states / name)

                await app.workers.wait_for_complete()
                await pilot.pause()
                await click('#new')
                assert isinstance(app.screen, NewSandbox)
                app.screen.query_one('#workspace', Input).value = str(workspace)
                await pilot.pause()
                app.screen.query_one('#name', Input).value = name
                await capture('new-80x24')
                await click('#continue')
                assert isinstance(app.screen, SettingsForm)
                app.screen.query_one('#open-editor', Checkbox).value = False
                await capture('review-80x24')
                previous = len(app.jobs)
                await click('#apply')
                await wait_for(lambda: isinstance(app.screen, ConfirmWithoutModel) or len(app.jobs) > previous,
                               'Creation did not reach the model choice or real job')
                if isinstance(app.screen, ConfirmWithoutModel):
                    await click('#yes')
                await finish_job(previous)
                state = states / name
                config = json.loads((state / 'config.json').read_text())
                original = sandbox.inspect(config, sandbox.names(config)[0])['Id']
                assert inside('cat', '/workspace/keep.txt') == marker.read_text()
                inside('sh', '-c', "printf 'Retained terminal home' > /home/node/tui-home.txt")
                passed('New and Create started a real sandbox through shipped terminal controls at 80x24')
                previous = len(app.jobs)
                await action('stop')
                await finish_job(previous)
                assert not sandbox.inspect(config, sandbox.names(config)[0])['State']['Running']
                await open_saved()
                passed('Open started the stopped sandbox and opened its saved browser client')
                await open_saved()
                passed('Open reopened the running sandbox without replacing its container')
                assert sandbox.inspect(config, sandbox.names(config)[0])['Id'] == original
                await click('#settings')
                assert isinstance(app.screen, SettingsMenu)
                choices = app.screen.query_one('#settings-actions', OptionList)
                choices.highlighted = next(i for i, (_, key) in enumerate(app.screen.actions) if key == 'editor-settings')
                choices.focus()
                await pilot.press('enter')
                await pilot.pause()
                assert isinstance(app.screen, EditorScreen)
                app.screen.query_one('#editor-uploads', Checkbox).value = True
                previous = len(app.jobs)
                await click('#editor-save')
                if isinstance(app.screen, Confirm):
                    await click('#yes')
                await finish_job(previous)
                assert editor_settings.load(state)['allow_uploads'] is True
                assert inside('cat', '/home/node/tui-home.txt') == 'Retained terminal home'
                passed('Settings saved a real editor change and preserved private home data')
                for key in ('stop', 'start'):
                    previous = len(app.jobs)
                    await action(key)
                    await finish_job(previous)
                assert sandbox.inspect(config, sandbox.names(config)[0])['Id'] == original
                assert inside('cat', '/home/node/tui-home.txt') == 'Retained terminal home'
                passed('Stop and Start resumed the same container with project and private home preserved')
                for width, height in ((120, 40), (220, 50), (80, 24)):
                    await pilot.resize_terminal(width, height)
                    await capture(f'dashboard-{width}x{height}')
                previous = len(app.jobs)
                await action('delete')
                await click('#yes')
                await finish_job(previous)
                assert not state.exists()
                assert marker.read_text() == 'Keep this project.\n'
                for kind in ('container', 'volume'):
                    args = ['ps', '-aq'] if kind == 'container' else ['volume', 'ls', '-q']
                    result = subprocess.run(['podman', *args, '--filter', f'label={sandbox.LABEL}={name}'],
                                            capture_output=True, text=True, check=True)
                    assert not result.stdout.strip(), result.stdout
                passed('named Delete removed owned fixture resources while keeping the host project')
        (output / 'result.json').write_text(json.dumps({'status': 'passed', 'checks': checks}, indent=2) + '\n')
        shutil.rmtree(root)
        recovery.write_text(json.dumps({**receipt, 'status': 'removed'}, indent=2) + '\n')
    except BaseException:
        recovery.write_text(json.dumps({**receipt, 'status': 'retained', 'completed_checks': checks}, indent=2) + '\n')
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(check(parser.parse_args().output.resolve()))
