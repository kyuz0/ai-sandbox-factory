"""Speech discovery through the authenticated toolbar with owned async results."""
import argparse
import asyncio
import copy
from pathlib import Path
import tempfile
from threading import Event
from unittest.mock import patch

from playwright.async_api import async_playwright, expect
from ai_sandbox_factory import browser_shell, settings_controls, voice_input
from ai_sandbox_factory.sandbox_options import options, write_json


async def check(output, browser_path=None):
    output.mkdir(parents=True, exist_ok=True)
    entered, release = Event(), Event()
    with tempfile.TemporaryDirectory(prefix='factory-voice-browser-') as folder:
        state = Path(folder) / 'example'; state.mkdir()
        config = {'name': 'example', 'primary_agent': 'pi', 'network': 'allowlist', 'options': options()}
        write_json(state / 'config.json', config); (state / 'allowlist.txt').write_text('example.test:443')
        shell = browser_shell.Shell(state)
        current = {'name': 'example', 'network': 'allowlist', 'controls': settings_controls.describe(config, state), 'editor': None, 'job': None}
        async def snapshot():
            return copy.deepcopy(current)
        shell.snapshot = snapshot
        server = await asyncio.start_server(shell.handle, '127.0.0.1', 0)
        shell.url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
        calls = []
        def catalogue(source, **kwargs):
            calls.append((source, kwargs))
            if kwargs.get('port') == '9002':
                entered.set(); release.wait(); return ['obsolete-result']
            if source == 'huggingface':
                raise ValueError('Speech model discovery HTTP 503: fixture service restarting. Retry.')
            return ['fixture-asr-one', 'fixture-asr-two']
        with patch.object(voice_input, 'catalogue', side_effect=catalogue), patch.object(shell, 'snapshot', side_effect=snapshot):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(**({'executable_path': str(browser_path)} if browser_path else {}))
                page = await browser.new_page(viewport={'width': 1200, 'height': 850})
                errors = []; page.on('pageerror', lambda error: errors.append(str(error)))
                try:
                    await page.add_init_script("""(() => {
                      const fetch = window.fetch; window.voiceResponses = 0;
                      window.fetch = async (...args) => {
                        const response = await fetch(...args);
                        if (String(args[0]).endsWith('/voice-models')) {
                          const text = response.text.bind(response);
                          response.text = async () => { try { return await text(); } finally { ++window.voiceResponses; } };
                        }
                        return response;
                      };
                    })()""")
                    await page.goto(shell.pair())
                    await page.locator('#handle').click(); await page.locator('#settings').click()
                    await page.locator('[data-section="models"]').click()
                    fold = page.locator('details[data-field-group="voice-input"]')
                    await expect(fold).not_to_have_attribute('open', '')
                    await expect(page.locator('#voice_input')).to_be_hidden()
                    await expect(page.locator('#voice-model-discover')).to_be_hidden()
                    await expect(page.locator('[data-section="voice-input"]')).to_have_count(0)
                    await fold.locator('summary').click()
                    await page.locator('#voice_input').check()
                    await expect(fold.locator('summary')).to_have_text('Voice input · On')
                    await page.locator('#voice_input_port').fill('9001')
                    await page.locator('#voice-model-discover').click()
                    await expect(page.locator('#voice-discovered-model')).to_be_visible()
                    await page.locator('#voice-discovered-model').select_option('fixture-asr-two')
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-two')
                    assert calls[-1] == ('local', {'port': '9001', 'url': ''})
                    await fold.locator('summary').click()
                    await expect(page.locator('#voice-model-discover')).to_be_hidden()
                    await fold.locator('summary').click()
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-two')
                    await page.locator('#voice_input_source').select_option('huggingface')
                    await expect(page.locator('#voice_input_port')).to_be_hidden()
                    await page.locator('#voice-model-discover').click()
                    await expect(page.locator('#voice-model-status')).to_contain_text('HTTP 503: fixture service restarting')
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-two')
                    await expect(page.locator('#voice-model-discover')).to_be_enabled()
                    await page.locator('#voice_input_source').select_option('openrouter')
                    await page.locator('#voice-model-discover').click()
                    await expect(page.locator('#voice-discovered-model')).to_be_visible()
                    await page.locator('#voice-discovered-model').select_option('fixture-asr-one')
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-one')
                    await page.screenshot(path=str(output / 'speech-models.png'))
                    await page.set_viewport_size({'width':390, 'height':844})
                    await fold.locator('summary').click()
                    await expect(page.locator('#voice-model-discover')).to_be_hidden()
                    await page.screenshot(path=str(output / 'speech-collapsed-narrow.png'))
                    await fold.locator('summary').click()
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-one')
                    await page.set_viewport_size({'width':1200, 'height':850})
                    await page.locator('#voice_input_source').select_option('local')
                    await page.locator('#voice_input_port').fill('9002')
                    await page.locator('#voice-model-discover').click()
                    async with asyncio.timeout(12):
                        while not entered.is_set():
                            await asyncio.sleep(.02)
                    await page.locator('[data-section="resources"]').click()
                    await page.locator('[data-section="models"]').click()
                    consumed = await page.evaluate('window.voiceResponses')
                    async with page.expect_response(lambda response: response.url.endswith('/voice-models')) as stale_reply:
                        release.set()
                    await (await stale_reply.value).finished()
                    await page.wait_for_function('(count) => window.voiceResponses > count', arg=consumed)
                    await page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                    await expect(page.locator('#voice-model-discover')).to_be_enabled()
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-one')
                    await expect(page.locator('#voice-discovered-model')).to_be_hidden()
                    entered.clear(); release.clear()
                    await page.locator('#voice-model-discover').click()
                    async with asyncio.timeout(12):
                        while not entered.is_set():
                            await asyncio.sleep(.02)
                    await page.locator('#voice_input_source').select_option('openrouter')
                    consumed = await page.evaluate('window.voiceResponses')
                    release.set()
                    await page.wait_for_function('(count) => window.voiceResponses > count', arg=consumed)
                    await page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                    await expect(page.locator('#voice-model-discover')).to_be_enabled()
                    await expect(page.locator('#voice-discovered-model')).to_be_hidden()
                    await expect(page.locator('#voice_input_model')).to_have_value('fixture-asr-one')
                    assert not errors, errors
                    print('PASS edited port/provider discovery, selection, diagnostics, preserved drafts and stale results after navigation and in-place source changes', flush=True)
                finally:
                    release.set()
                    await browser.close()
                    server.close(); await server.wait_closed()
                    await asyncio.gather(*list(shell.tasks))
                    shell.request_service.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--browser', type=Path)
    args = parser.parse_args()
    asyncio.run(check(args.output, args.browser))
