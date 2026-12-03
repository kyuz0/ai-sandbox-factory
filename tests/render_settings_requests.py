"""Render settings-request states with the shipped TUI styles."""
import argparse
import asyncio
import copy
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from ai_sandbox_factory import settings_requests
from ai_sandbox_factory.sandbox_tui import Cockpit, DEFAULT_SETTINGS, SandboxAlerts
from ai_sandbox_factory.settings_requests_ui import SettingsRequest
from test_settings_requests_ui import Manager, record
from test_sandbox_jobs import wait_for
from test_tui import FakeService
from textual.widgets import Button


async def render(output, mono=False, png=False):
    output.mkdir(parents=True, exist_ok=True)
    if mono: os.environ['NO_COLOR'] = '1'
    else: os.environ.pop('NO_COLOR', None)
    files = []
    for size in ((80,24),(120,40),(220,50)):
        with tempfile.TemporaryDirectory() as temporary, \
             patch('ai_sandbox_factory.updates.available_update',return_value=None), \
             patch('ai_sandbox_factory.sandbox_tui.load_defaults',side_effect=lambda:copy.deepcopy(DEFAULT_SETTINGS)), \
             patch.dict(os.environ,{'SANDBOX_REGISTRY_DIR': temporary + '/registry'}):
            app = Cockpit(Path(temporary), FakeService([]))
            async with app.run_test(size=size) as pilot:
                for name in ('pending','packages','setup','applying','failed'):
                    manager = Manager()
                    if name == 'packages':
                        from ai_sandbox_factory.system_packages import INSTALL_NOTES, REQUEST_NOTES
                        manager.current['request']['intent'] = {'type':'install_system_packages','packages':['jq','poppler-utils']}
                        manager.current = settings_requests.presentation(manager.current)
                        manager.reviewed.update(summary=manager.current['summary'], notes=list(REQUEST_NOTES), information=list(INSTALL_NOTES), approve_label='Approve installation')
                    elif name == 'setup':
                        manager.current['request']['intent'] = {'type':'set_web_search_enabled','enabled':True}
                        manager.current = settings_requests.presentation(manager.current)
                        manager.reviewed.update(ready=False, summary=['Turn Web Search on'], notes=[], setup_section='web-search',
                            message='Web Search has no ready provider. Configure Web Search, then review this request again.')
                    elif name != 'pending':
                        manager.current = settings_requests.presentation({**manager.current,'state':name,
                            'message':'Applying the approved change.' if name == 'applying' else
                                      'The gateway update exited with status 125. The previous rules were restored. Review the current settings before retrying.'})
                        if name == 'failed': manager.current['host_error'] = 'Podman could not restart the gateway (exit 125): connection reset by peer.'
                    screen = SettingsRequest(record(),manager=manager)
                    await app.push_screen(screen)
                    await wait_for(pilot,lambda:screen.current is not None and screen.query_one('#request-back',Button).region.height == 1 and (name not in ('pending','packages') or screen.review is not None))
                    await pilot.pause()
                    path = output / f'request-{name}-{size[0]}x{size[1]}.svg'
                    path.write_text(app.export_screenshot())
                    files.append(path)
                    await app.pop_screen(); await pilot.pause()
                await app.push_screen(SandboxAlerts(record()))
                await pilot.pause()
                path = output / f'request-alert-{size[0]}x{size[1]}.svg'
                path.write_text(app.export_screenshot()); files.append(path)
    if png:
        from playwright.async_api import async_playwright
        import xml.etree.ElementTree as ET
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            try:
                page = await browser.new_page()
                for path in files:
                    root = ET.parse(path).getroot()
                    await page.set_viewport_size({'width':round(float(root.attrib.get('width', root.attrib['viewBox'].split()[2]))),'height':round(float(root.attrib.get('height', root.attrib['viewBox'].split()[3])))})
                    await page.goto(path.resolve().as_uri())
                    await page.screenshot(path=str(path.with_suffix('.png')))
            finally:
                await browser.close()


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--mono',action='store_true')
    parser.add_argument('--png',action='store_true')
    args=parser.parse_args()
    asyncio.run(render(args.output,args.mono,args.png))
