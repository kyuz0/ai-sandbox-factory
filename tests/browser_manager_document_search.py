"""Native document-search Apply and controlled catalogue ordering in the built UI."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import expect, sync_playwright
from ai_sandbox_factory import inference, manager, manager_application, operations
from ai_sandbox_factory.sandbox_options import write_json
from manager_geometry import assert_action_error_revealed, assert_action_groups, assert_page_width, settle_disclosures


def check(output):
    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix='factory-document-search-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        state, workspace = root / 'state', root / 'project'
        workspace.mkdir()
        (workspace / 'user.txt').write_text('Keep these documents.')
        name = 'manager-documents-' + uuid.uuid4().hex[:8]
        service = operations.Service(state)
        cleanup.callback(service.close)

        def log(line):
            with (output / 'progress.log').open('a') as file:
                file.write(line + '\n')

        def remove():
            if (state / name / 'config.json').exists():
                service.run(['delete', name], log)

        cleanup.callback(remove)
        creation = root / 'creation.json'
        write_json(creation, {'workspace': str(workspace), 'profile': 'base', 'primary_agent': 'pi',
            'engine': 'podman', 'memory': '4g', 'image_source': 'prebuilt', 'editor': 'pi',
            'options': {'browser': False}, 'local_model_ports': '', 'model_providers': {}})
        service.run(['create', name, '--config', str(creation), '--start', '--json'], log)
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        errors, jobs = [], []
        with sync_playwright() as playwright, ExitStack() as browser_cleanup:
            browser = playwright.chromium.launch()
            browser_cleanup.callback(browser.close)
            page = browser.new_page(viewport={'width': 1536, 'height': 1024}, reduced_motion='reduce')
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url)
            expect(page).to_have_title('AI Sandbox Factory')

            def settings():
                page.get_by_role('navigation', name='Main navigation').get_by_role('button', name='Sandboxes', exact=True).click()
                page.get_by_role('row').filter(has=page.get_by_text(name, exact=True)).get_by_role('button', name='Settings', exact=True).click()
                page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Document search', exact=False).click()

            def apply():
                page.get_by_role('button', name='Review all changes', exact=True).click()
                expect(page.get_by_role('heading', name='Review changes', exact=True)).to_be_visible()
                with page.expect_response(lambda response: response.url.endswith('/apply')) as response:
                    page.get_by_role('button', name='Apply all changes', exact=True).click()
                assert response.value.status == 200, response.value.text()
                job = response.value.json()
                card = page.locator(f'[data-job-id="{job["id"]}"]')
                expect(card.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain)$'), timeout=600000)
                app = manager_application.Application(state)
                try:
                    receipt = app.job(job['id'])
                    assert receipt['status'] == 'succeeded', receipt
                finally:
                    app.close()
                jobs.append(job['id'])

            settings()
            page.get_by_label('Document search mode', exact=True).select_option('endpoint')
            page.get_by_label('Embedding service', exact=True).select_option('@custom')
            page.get_by_label('Embedding API base URL', exact=True).fill('https://embed.fixture.test/v1')
            page.get_by_label('Embedding model ID', exact=True).fill('fixture-embedding')
            areas = page.get_by_role('navigation', name='Settings areas')
            areas.get_by_role('button', name='Communications', exact=False).click()
            page.get_by_role('switch', name='Enable Slack tools', exact=True).check()
            areas.get_by_role('button', name='Resources & environment', exact=False).click()
            page.get_by_label('Memory limit', exact=True).fill('5g')
            areas.get_by_role('button', name='Document search', exact=False).click()
            expect(page.get_by_label('Embedding model ID', exact=True)).to_have_value('fixture-embedding')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_function("""() => {
                const rectangle = document.querySelector('footer.draft-footer')?.getBoundingClientRect();
                const reserve = parseFloat(document.documentElement.style.getPropertyValue('--draft-scroll-reserve'));
                return rectangle?.width > 0 && rectangle?.height > 0 && reserve >= innerHeight - rectangle.top + 19;
            }""")
            model = page.get_by_label('Embedding model ID', exact=True)
            model.scroll_into_view_if_needed()
            rectangle, footer = model.bounding_box(), page.locator('footer.draft-footer').bounding_box()
            assert rectangle and footer and rectangle['width'] > 0 and rectangle['height'] > 0
            assert rectangle['y'] + rectangle['height'] <= footer['y'], 'Embedding input overlaps the fixed actions'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(output / 'documents-narrow.png'))
            page.set_viewport_size({'width': 1536, 'height': 1024})
            apply()
            config = service.config(name)
            assert config['memory'] == '5g'
            assert config['options']['knowledge_embedding_model'] == 'fixture-embedding'
            assert config['options']['knowledge_embedding_provider'] == '@custom'
            assert config['options']['communications']['slack'] is True
            slack_script = "const s=JSON.parse(require('fs').readFileSync('/home/node/.pi/agent/settings.json')); console.log(JSON.stringify(s.extensions.includes('/opt/pi-communications/extension.mjs')));"
            slack = service.capture('exec', name, 'node', '-e', slack_script)
            assert slack.returncode == 0 and json.loads(slack.stdout) is True, 'Slack permission did not register its installed extension'
            assert service.communication_status(name) == {'botToken': False, 'userToken': False}, 'Enabling access copied unexpected credentials'
            actual = service.capture('exec', name, 'printenv', 'PI_KNOWLEDGE_EMBEDDING', 'PI_KNOWLEDGE_EMBEDDING_BASE_URL')
            assert actual.returncode == 0, actual.stderr
            assert actual.stdout.splitlines() == ['openai:fixture-embedding', inference.embedding_client_url(config)]
            settings()
            page.get_by_label('Document search mode', exact=True).select_option('off')
            page.get_by_role('navigation', name='Settings areas').get_by_role('button', name='Communications', exact=False).click()
            page.get_by_role('switch', name='Enable Slack tools', exact=True).uncheck()
            apply()
            config = service.config(name)
            assert config['options']['knowledge_embedding'] == 'off'
            assert not config['options']['knowledge_embedding_model']
            assert config['options']['communications']['slack'] is False
            slack = service.capture('exec', name, 'node', '-e', slack_script)
            assert slack.returncode == 0 and json.loads(slack.stdout) is False, 'Disabled Slack permission retained its managed extension'

            # A nonsecret configured OpenRouter connection is a valid saved
            # setup state. Intercept catalogue HTTP here to force UI ordering;
            # receiving-route and filtering behavior has separate owner tests.
            config['hosted_connections'] = {'openrouter': {}}
            write_json(state / name / 'config.json', config)
            settings()
            page.get_by_label('Document search mode', exact=True).select_option('endpoint')
            page.get_by_label('Embedding service', exact=True).select_option('openrouter')
            page.get_by_label('Embedding model ID', exact=True).fill('typed-before-discovery')
            held = []
            page.route('**/embedding-catalogue', lambda route: held.append(route))

            def find():
                assert not held, 'An earlier catalogue transport was not resolved'
                page.get_by_role('button', name='Find embedding models', exact=True).click()
                expect(page.get_by_role('button', name='Finding embedding models…', exact=True)).to_be_disabled()
                deadline = time.monotonic() + 10
                while not held:
                    if time.monotonic() >= deadline:
                        raise AssertionError('The discovery producer did not reach its controlled catalogue transport')
                    page.wait_for_timeout(10)
                assert len(held) == 1
                return held.pop()

            pending = find()
            page.get_by_label('Embedding model ID', exact=True).fill('typed-during-discovery')
            page.get_by_label('Embedding service', exact=True).select_option('@custom')
            page.get_by_label('Embedding service', exact=True).select_option('openrouter')
            with page.expect_response(lambda response: response.url.endswith('/embedding-catalogue')):
                pending.fulfill(status=200, json={'models': ['abandoned-model']})
            expect(page.get_by_label('Embedding model ID', exact=True)).to_have_value('typed-during-discovery')
            expect(page.get_by_label('abandoned-model', exact=True)).to_have_count(0)
            model = page.get_by_label('Embedding model ID', exact=True)
            lookup = page.get_by_role('button', name='Find embedding models', exact=True)
            model.press('Tab')
            expect(lookup).to_be_focused()
            for _ in range(2):
                find().fulfill(status=409, json={'error': 'Synthetic catalogue temporarily unavailable'})
                alert = page.get_by_role('alert')
                expect(alert).to_contain_text('Synthetic catalogue temporarily unavailable')
                assert_action_error_revealed(page, alert)
                expect(model).to_have_value('typed-during-discovery')
            find().fulfill(status=200, json={'models': []})
            expect(page.get_by_text('No embedding models found.', exact=False)).to_be_visible()
            expect(model).to_have_value('typed-during-discovery')
            find().fulfill(status=200, json={'models': ['embedding-a', 'embedding-b', 'long-model-' * 9, *[f'server-{i}' for i in range(12)]]})
            choices = page.get_by_role('group', name='Embedding models', exact=True)
            expect(choices).to_be_visible()
            for width in (390, 820, 1440):
                page.set_viewport_size({'width': width, 'height': 960})
                settle_disclosures(page)
                model.evaluate("el => el.scrollIntoView({block:'center'})")
                assert_page_width(page)
                assert_action_groups(page)
                entry, button, results = [node.bounding_box() for node in (model, lookup, choices)]
                assert all(box and min(box['width'], box['height']) > 0 for box in (entry, button, results))
                assert results['y'] > button['y'] + button['height']
                if width <= 820:
                    assert button['y'] >= entry['y'] + entry['height'] + 8
                    assert abs(button["x"] - entry["x"]) <= 1
                else:
                    assert button['x'] >= entry['x'] + entry['width'] + 8
                    assert abs(button['y'] + button['height'] - entry['y'] - entry['height']) <= 1
                page.screenshot(path=str(output / f'embedding-lookup-{width}.png'))
            with page.expect_response(lambda response: response.request.method == 'POST' and response.url.endswith('/draft')
                    and 'embedding-b' in (response.request.post_data or '')):
                page.get_by_label('embedding-b', exact=True).check()
            expect(page.get_by_label('Embedding model ID', exact=True)).to_have_value('embedding-b')
            search = choices.get_by_role('searchbox', name='Search embedding models')
            choices.get_by_role('button', name='Next', exact=True).click()
            expect(choices.get_by_role('status')).to_have_text('9–15 of 15 models')
            search.fill('no matches')
            expect(choices.get_by_role('status')).to_contain_text('No matching models')
            search.fill('embedding')
            expect(choices.get_by_role('status')).to_have_text('1–2 of 2 models')
            find().fulfill(status=409, json={'error': 'Synthetic refresh failure'})
            assert_action_error_revealed(page, page.get_by_role('alert'))
            expect(search).to_have_value('embedding')
            expect(choices.get_by_label('embedding-b', exact=True)).to_be_checked()
            expect(model).to_have_value('embedding-b')
            assert not errors, errors
            assert (workspace / 'user.txt').read_text() == 'Keep these documents.'
            result = {'status': 'passed', 'sandbox': name, 'jobs': jobs,
                'flows': ['combined semantic-search/resource Apply', 'actual installed embedding environment',
                          'combined Slack access registers and removes managed extension without credentials',
                          'keyword reset preserves documents', 'draft retained across sections', 'narrow layout',
                          'old catalogue after source switch ignored', 'typing retained through discovery failure and retry',
                          'explicit model selection autosaved'], 'console_errors': errors,
                'external_inference_requests': 0}
    report.write_text(json.dumps(result) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    check(parser.parse_args().output.resolve())
