"""Exercise private creation choices, new workspaces and explicit instance-bound follow-ups."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]
from argon2 import PasswordHasher
from playwright.sync_api import expect, sync_playwright

from ai_sandbox_factory import editor_settings, manager, manager_creation_followups, manager_jobs, operations
from ai_sandbox_factory.manager_store import Store, atomic_json
from manager_geometry import assert_action_groups, assert_page_width, settle_disclosures, stub_application_update


def check_advisor_groups(page, panel, output):
    codex = panel.get_by_role('switch', name='Codex (OpenAI)', exact=True)
    claude = panel.get_by_role('switch', name='Claude (Anthropic)', exact=True)
    copy = panel.get_by_role('switch', name='Copy Codex (OpenAI) sign-in from this computer', exact=True)
    codex.check()
    expect(copy).not_to_be_checked()
    copy.press('Space')
    claude.check()
    summary = panel.locator(':scope > summary')
    expect(summary.locator('span')).to_have_text('Codex, Claude')
    summary.press('Enter')
    expect(copy).not_to_be_visible()
    summary.press('Enter')
    expect(copy).to_be_checked()
    for width in (390, 820, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        settle_disclosures(page)
        panel.evaluate("el => el.scrollIntoView({block:'start'})")
        assert_page_width(page)
        assert_action_groups(page)
        parent, child, following = [node.bounding_box() for node in (codex, copy, claude)]
        assert all(box and min(box['width'], box['height']) > 0 for box in (parent, child, following))
        assert child['x'] > parent['x'] and abs(parent['x'] - following['x']) <= 1
        assert parent['y'] + parent['height'] < child['y'] < following['y'] - child['height']
        page.screenshot(path=str(output / f'creation-advisors-{width}.png'))
    codex.uncheck()
    expect(copy).to_have_count(0)
    expect(summary.locator('span')).to_have_text('Claude')
    claude.uncheck()
    summary.press('Enter')


def check_dependent_fields(page, panel, output):
    editor = panel('editor-settings')
    slack = panel('communications')

    def control(owner, name):
        return owner.get_by_label(name, exact=True)

    password = control(editor, 'Require a password')
    entry = control(editor, 'New editor password')
    https = control(editor, 'Use an HTTPS certificate and key')
    certificate = control(editor, 'Certificate file on this computer')
    key = control(editor, 'Private key file on this computer')
    enable = control(slack, 'Enable Slack tools')
    bot = control(slack, 'Set bot token')
    user = control(slack, 'Set user token')
    bot_token = control(slack, 'Bot token')
    user_token = control(slack, 'User token')

    for switch, child in ((password, entry), (https, certificate), (enable, bot),
                          (bot, bot_token), (user, user_token)):
        expect(child).to_have_count(0)
        switch.press('Space')
        expect(switch).to_be_focused()
        switch.press('Tab')
        expect(child).to_be_focused()
    certificate.press('Tab')
    expect(key).to_be_focused()
    bot_token.fill('synthetic-draft')
    bot_token.press('Tab')
    expect(user).to_be_focused()
    summary = slack.locator(':scope > summary')
    expect(summary.locator('span')).to_have_text('Slack on')
    summary.press('Enter')
    expect(bot_token).not_to_be_visible()
    summary.press('Enter')
    expect(bot_token).to_have_value('synthetic-draft')
    expect(editor.locator(':scope > summary span')).to_contain_text('Password · HTTPS')

    for width in (390, 820, 1440):
        page.set_viewport_size({'width': width, 'height': 980})
        settle_disclosures(page)
        assert_page_width(page)
        assert_action_groups(page)
        for name, controls in (
            ('security', [password, entry, https, certificate, key]),
            ('slack', [enable, bot, bot_token, user, user_token]),
        ):
            controls[0].evaluate("el => el.scrollIntoView({block:'start'})")
            boxes = [node.bounding_box() for node in controls]
            assert all(box and min(box['width'], box['height']) > 0 for box in boxes)
            for first, second in zip(boxes, boxes[1:]):
                if name == 'security' and second is boxes[-1] and width == 1440:
                    assert second['x'] >= first['x'] + first['width'] + 12
                    assert abs(second['y'] - first['y']) <= 1
                else:
                    assert second['y'] >= first['y'] + first['height'] + 8
            if name == 'security':
                assert boxes[1]['x'] > boxes[0]['x'] == boxes[2]['x'] < boxes[3]['x']
                if width <= 820:
                    assert boxes[3]['x'] == boxes[4]['x'] and boxes[3]['width'] == boxes[4]['width']
            else:
                assert boxes[0]['x'] < boxes[1]['x'] == boxes[3]['x'] < boxes[2]['x'] == boxes[4]['x']
            page.screenshot(path=str(output / f'creation-{name}-{width}.png'))
    bot_token.fill('')
    for switch in (bot, user, enable, password, https):
        switch.uncheck()
    expect(bot).to_have_count(0)
    expect(key).to_have_count(0)
    expect(summary.locator('span')).to_have_text('Slack off')
    summary.press('Enter')


def check_voice_setup(page, panel, output):
    switch = panel.get_by_role('switch', name='Enable voice input in FrostPi')
    service = panel.get_by_label('Speech service', exact=True)
    port = panel.get_by_label('Speech-to-text server port', exact=True)
    model = panel.get_by_label('Speech-to-text model ID', exact=True)
    find = panel.get_by_role('button', name='Find speech models', exact=True)
    language = panel.get_by_label('Language (optional)', exact=True)
    switch.press('Space')
    expect(find).to_be_disabled()
    port.fill('8081')
    model.fill('fixture-transcription-model')
    language.fill('it')
    model.press('Tab')
    expect(find).to_be_focused()
    find.press('Tab')
    expect(language).to_be_focused()
    for source in ('custom', 'openrouter', 'local'):
        service.select_option(source)
        if source == 'custom':
            expect(find).to_be_disabled()
            panel.get_by_label('Transcription API base URL').fill('https://speech.example.test/v1')
        expect(find).to_be_enabled()
        expect(port).to_have_count(int(source == 'local'))
        for width in (390, 820, 1440):
            page.set_viewport_size({'width': width, 'height': 920})
            settle_disclosures(page)
            switch.evaluate("el => el.scrollIntoView({block:'start'})")
            assert_page_width(page)
            assert_action_groups(page)
            boxes = [node.bounding_box() for node in (switch, service, model, find, language)]
            assert all(box and min(box['width'], box['height']) > 0 for box in boxes)
            toggle, server, entry, button, last = boxes
            assert toggle['y'] + toggle['height'] < server['y'] < entry['y']
            assert server['x'] == entry['x'] == last['x'] and last['y'] > button['y'] + button['height']
            if width == 390:
                assert button['y'] >= entry['y'] + entry['height'] + 8
            else:
                assert button['x'] >= entry['x'] + entry['width'] + 8
                assert abs(button['y'] + button['height'] - entry['y'] - entry['height']) <= 1
                if source == 'local':
                    address = port.bounding_box()
                    assert address and address['width'] > 0 and address['height'] > 0
                    assert abs(address['x'] - button['x']) <= 1
            page.screenshot(path=str(output / f'voice-{source}-{width}.png'))
    switch.press('Space')
    expect(service).to_have_count(0)
    switch.press('Space')
    expect(port).to_have_value('8081')
    expect(model).to_have_value('fixture-transcription-model')
    expect(language).to_have_value('it')
    switch.press('Space')


def check_port_edits(page, models, ports, editor):
    toggle = models.locator(':scope > summary')
    ports.fill('70000')
    expect(models.locator('.port-issue')).to_contain_text('65535')
    toggle.press('Enter')
    expect(toggle).to_contain_text('Check local model ports')
    toggle.press('Enter')
    pattern = '**/api/creation/choices'
    page.route(pattern, lambda route: route.fulfill(status=503, json={'error': 'Key service unavailable'}), times=1)
    ports.fill('8338')
    expect(models.locator('.port-issue')).to_contain_text('Key service unavailable')
    models.get_by_role('button', name='Try again', exact=True).press('Enter')
    expect(models.get_by_label('API key for port 8338', exact=True)).to_be_visible()

    def hold_change(change):
        held = []
        page.route(pattern, lambda route: held.append(route), times=1)
        with page.expect_request(lambda req: req.url.endswith('/api/creation/choices')):
            change()
        deadline = time.monotonic() + 15
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert held
        return held[0]

    def release(route):
        with page.expect_response(lambda res: res.request == route.request):
            route.fulfill(response=route.fetch())

    # A port edit during an editor change must also finish updating the editor.
    mode = editor.get_by_role('combobox', name='Editor', exact=True)
    password = editor.get_by_label('Require a password', exact=True)
    expect(password).to_be_visible()
    changing_editor = hold_change(lambda: mode.select_option('pi'))
    ports.fill('8340')
    expect(models.get_by_label('API key for port 8340', exact=True)).to_be_visible()
    expect(password).to_have_count(0)
    release(changing_editor)
    mode.select_option('browser')
    expect(password).to_be_visible()

    # Hold the earlier response until the newer port is editable.
    earlier = hold_change(lambda: ports.fill('8339'))
    ports.fill('8341')
    current = models.get_by_label('API key for port 8341', exact=True)
    expect(current).to_be_visible()
    release(earlier)
    current.select_option('enter')
    expect(models.get_by_label('API key for port 8339', exact=True)).to_have_count(0)


def wait_activation_expired(page):
    # Playwright's evaluate itself grants user activation. Observe once inside a
    # later browser task, after the ordinary Chromium activation interval.
    active = page.evaluate("""() => new Promise(resolve => {
        setTimeout(() => resolve(navigator.userActivation.isActive), 6000);
    })""")
    assert not active, 'Browser transient user activation did not expire'


def check(output, *, followups_only=False):
    output.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='creation-private-', dir=output))
    names = ['setup-new-' + uuid4().hex[:9], 'setup-copy-' + uuid4().hex[:9]]
    password, key = 'synthetic-created-editor-password', 'synthetic-creation-model-key'
    results = []
    state = root / 'state'
    with ExitStack() as cleanup:
        cleanup.enter_context(patch.dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'packages')))
        operations.save_defaults({'engine':'podman','image_source':'prebuilt','local_model_ports':None,
                                  'model_providers':{}, 'subagents':False,'open_editor':False})
        store = Store(state)
        url = manager.start(state)
        cleanup.callback(manager.stop, state)
        driver = cleanup.enter_context(sync_playwright())
        browser = driver.chromium.launch()
        cleanup.callback(browser.close)
        page = browser.new_page(viewport={'width':1440,'height':900})
        stub_application_update(page)
        page.set_default_timeout(15000)
        errors = []
        page.on('pageerror', lambda error:errors.append(str(error)))
        page.goto(url)
        def button(name, owner=page):
            return owner.get_by_role('button', name=name, exact=True)
        def panel(identifier):
            if button('Continue to settings').is_visible():
                button('Continue to settings').click()
            node = page.locator(f'details[data-category-id="{identifier}"]')
            if node.get_attribute('open') is None:
                node.locator(':scope > summary').click()
            return node
        def edit(identity, project):
            if button('Review sandbox').is_visible():
                button('Back').click()
            page.get_by_label('Sandbox name',exact=True).fill(identity)
            page.get_by_label('Workspace folder',exact=True).fill(str(project))
        def choose_hosted(models):
            table = models.get_by_role('table', name='Built-in hosted providers', exact=True)
            chooser = models.get_by_role('region', name='Available Built-in hosted providers', exact=True)
            available = chooser.get_by_role('table', name='Available Built-in hosted providers', exact=True)
            search = chooser.get_by_role('searchbox', name='Search Available Built-in hosted providers', exact=True)
            connect = button('Add hosted provider…', models)
            expect(table).to_have_count(0)
            expect(button('Add OpenRouter', models)).to_have_count(0)
            connect.focus()
            connect.press('Enter')
            expect(search).to_be_focused()
            add = button('Add OpenRouter', models)
            add.focus()
            add.press('Enter')
            expect(chooser).to_have_count(0)
            expect(table.get_by_role('row')).to_have_count(2)
            expect(models.locator(':scope > summary')).to_contain_text('OpenRouter')
            expect(models.locator(':scope > summary')).not_to_contain_text('Local speech server')
            expect(models.get_by_label('Local model ports', exact=True)).to_be_visible()
            hosted = models.locator('[data-control="hosted:openrouter"]')
            expect(hosted.get_by_label('Enable OpenRouter', exact=True)).to_be_focused()
            label = hosted.get_by_label('Save key on this computer as (optional)', exact=True)
            private = hosted.get_by_label('API key', exact=True)
            label.fill('Team development access')
            private.fill(key)
            connect.click()
            search.fill('Bedrock')
            expect(available.get_by_role('row')).to_have_count(2)
            expect(available).to_contain_text('Choose an AWS region')
            expect(label).to_have_value('Team development access')
            expect(private).to_have_value(key)
            search.fill('Azure')
            button('Add Azure / Foundry', chooser).click()
            azure = models.locator('[data-control="hosted:azure"]')
            expect(azure.get_by_label('Enable Azure / Foundry', exact=True)).to_be_focused()
            endpoint = azure.get_by_label('Azure HTTPS endpoint', exact=True)
            endpoint.fill('https://team-development.openai.azure.com')
            expect(table.get_by_role('row')).to_have_count(3)
            azure.get_by_label('Enable Azure / Foundry', exact=True).press('Space')
            expect(connect).to_be_focused()
            expect(azure).to_have_count(0)
            button('Edit OpenRouter', models).click()
            expect(label).to_have_value('Team development access')
            expect(private).to_have_value(key)
            hosted.get_by_label('Enable OpenRouter', exact=True).press('Space')
            expect(connect).to_be_focused()
            expect(table).to_have_count(0)
            expect(hosted).to_have_count(0)
            expect(button('Add OpenRouter', models)).to_have_count(0)
            connect.click()
            search.fill('OpenRouter')
            button('Add OpenRouter', chooser).click()
            expect(label).to_have_value('Team development access')
            expect(private).to_have_value(key)
            models.locator(':scope > summary').click()
            expect(private).not_to_be_visible()
            models.locator(':scope > summary').click()
            expect(private).to_have_value(key)
            connect.click()
            search.fill('Azure')
            button('Add Azure / Foundry', chooser).click()
            expect(endpoint).to_have_value('https://team-development.openai.azure.com')
            azure.get_by_label('Enable Azure / Foundry', exact=True).press('Space')
            button('Edit OpenRouter', models).click()
            connect.click()
            search.fill('')
            for width in (1440, 820, 390):
                page.set_viewport_size({'width': width, 'height': 900})
                table.scroll_into_view_if_needed()
                assert_page_width(page)
                assert_action_groups(page)
                row = table.get_by_role('row').filter(has=page.get_by_role('button', name='Edit OpenRouter', exact=True))
                box = row.bounding_box()
                assert box and box['height'] > 0
                if width == 1440:
                    assert box['height'] <= 58, box
                if width == 390:
                    for item in (table.get_by_role('columnheader', name='Provider', exact=True),
                                 row.get_by_role('button', name='OpenRouter, view details')):
                        assert item.evaluate("""element => {
                            const range = document.createRange();
                            range.selectNodeContents(element);
                            return range.getClientRects().length === 1;
                        }"""), 'The short provider header and name must fit without breaking a word'
                page.screenshot(path=str(output / f'creation-providers-{width}.png'))
            page.set_viewport_size({'width': 1440, 'height': 900})
            connect.click()
            expect(chooser).to_have_count(0)
            label.fill('')
            private.fill('')
            connectors = panel('connectors')
            ssh_setup = connectors.locator('[data-control="ssh-setup"]')
            expect(ssh_setup).to_have_count(0)
            button('Configure AWS', connectors).click()
            expect(connectors.get_by_label('AWS access', exact=True)).to_be_visible()
            expect(ssh_setup).to_have_count(0)
            button('Configure SSH & Git', connectors).click()
            method = ssh_setup.get_by_label('After creation', exact=True)
            method.select_option('import')
            duration = ssh_setup.get_by_label('Unlock duration', exact=True)
            duration.fill('4h')
            button('Configure AWS', connectors).click()
            expect(ssh_setup).to_have_count(0)
            button('Configure SSH & Git', connectors).click()
            expect(method).to_have_value('import')
            expect(duration).to_have_value('4h')
            for width in (1440,820,390):
                page.set_viewport_size({'width':width,'height':900})
                duration.scroll_into_view_if_needed()
                assert_page_width(page)
                assert_action_groups(page)
                box = duration.bounding_box()
                assert box and box['width'] > 0 and box['x'] >= 0 and box['x'] + box['width'] <= width + 1
                page.screenshot(path=str(output / f'creation-ssh-scope-{width}.png'))
            page.set_viewport_size({'width':1440,'height':900})
            method.select_option('later')
            button('Hide SSH & Git settings', connectors).click()
            expect(ssh_setup).to_have_count(0)
            results.append('Selected-only provider table and searchable Add preserve multiple public/private drafts through disabling, filtering and collapse')
            results.append('SSH key setup belongs only to Configure SSH and retains its public draft across connector selection')
            return hosted
        def save():
            expect(page.get_by_text('Draft saved on this computer',exact=True)).to_be_visible()
        def review():
            with page.expect_response(lambda r:r.url.endswith('/api/creation/review')) as response:
                button('Review sandbox').click()
            assert response.value.ok, response.value.text()
            expect(page.get_by_role('heading',name='Review new sandbox')).to_be_visible()
            return response.value.json()
        def submit(name):
            with page.expect_response(lambda r:r.url.endswith('/api/creation/apply')) as response:
                button('Create and start sandbox').click()
            assert response.value.ok, response.value.text()
            job_id = response.value.json()['id']
            row = page.locator(f'[data-job-id="{job_id}"]')
            expect(row.locator('.job-status')).to_have_attribute('data-status', re.compile('^(succeeded|failed|uncertain|cancelled)$'),timeout=600000)
            job = store.get('jobs', job_id)
            assert job['status'] == 'succeeded', job.get('error')
            assert job['name'] == name
            return job
        def details(job_id):
            row = page.locator(f'[data-job-id="{job_id}"]')
            button('View details', row).click()
            return page.locator(f'[data-job-details="{job_id}"]')

        try:
            nav = page.get_by_role('navigation', name='Main navigation')
            if followups_only:
                button('New sandbox').click()
                choose_hosted(panel('models'))
                editor = panel('editor-settings')
                editor.get_by_label('Require a password',exact=True).check()
                password_input = editor.get_by_label('New editor password',exact=True)
                password_input.fill(password)
                tls = editor.get_by_label('Use an HTTPS certificate and key',exact=True)
                tls.check()
                certificate = editor.get_by_label('Certificate file on this computer',exact=True)
                certificate.fill('/private-fixture/certificate.pem')
                expect(password_input).to_have_value(password)
                tls.uncheck()
                expect(password_input).to_have_value(password)
                tls.check()
                expect(certificate).to_have_value('/private-fixture/certificate.pem')
                certificate.fill('')
                password_input.fill('')
                save()
                results.append('Editing TLS preserved the private password and inactive certificate choice')
                # Exercise the standalone Jobs route without creating or restarting a sandbox.
                target = state / names[0]
                target.mkdir()
                config = {'name': names[0], 'engine': 'podman', 'network': 'allowlist',
                          'options': {}, 'model_providers': [], 'workspace': str(root),
                          'subagents': False, 'memory': '4g', 'profile': {'name': 'base'}}
                atomic_json(target / 'config.json', config)
                instance = uuid4().hex
                atomic_json(target / '.manager-instance', instance)
                created = {'id': uuid4().hex, 'invocation': uuid4().hex, 'status': 'succeeded',
                           'name': names[0], 'kind': 'creation', 'created': time.time(),
                           'updated': time.time(), 'steps': [], 'instance': instance,
                           'title': 'Create sandbox', 'root': store.identity, 'creation_client': 'browser',
                           'setup_choices': manager_creation_followups.available({'open_editor': True},config,target)}
                store.put('jobs', created['id'], created)
                button('Jobs', nav).click()
            else:
                button('New sandbox').click()
                panel('folders')
                first = root / 'project folder created only after review' / 'project'
                edit(names[0], first)
                page.get_by_label('Create the workspace folder if it does not exist',exact=True).check()
                check_dependent_fields(page, panel, output)
                check_advisor_groups(page, panel('advisors'), output)
                models = panel('models')
                ports = models.get_by_label('Local model ports', exact=True)
                expect(ports).to_be_visible()
                expect(models.locator('details').filter(has=ports)).to_have_count(0)
                check_voice_setup(page, models, output)
                check_port_edits(page, models, ports, panel('editor-settings'))
                toggle = models.locator(':scope > summary')
                toggle.press('Enter')
                expect(ports).not_to_be_visible()
                toggle.press('Enter')
                expect(ports).to_have_value('8341')
                local = models.locator('[data-control="local-key:8341"]')
                expect(local.get_by_label('API key for port 8341', exact=True)).to_have_value('enter')
                save()
                nav = page.get_by_role('navigation', name='Main navigation')
                button('Sandboxes', nav).click()
                button('New sandbox').click()
                page.get_by_text('Saved creation drafts', exact=True).click()
                with page.expect_response(lambda reply: reply.url.endswith('/api/creation/choices')):
                    button('Resume ' + names[0]).click()
                models = panel('models')
                expect(local.get_by_label('API key for port 8341', exact=True)).to_have_value('enter')
                expect(local.get_by_label('API key', exact=True)).to_have_value('')
                local.get_by_label('API key for port 8341', exact=True).select_option('later')
                save()
                ports.fill('')
                expect(local).to_have_count(0)
                results.append('Resumed local model recipient matches the edited port and requires key reentry')
                hosted = choose_hosted(models)
                hosted.get_by_label('API key',exact=True).fill(key)
                editor = panel('editor-settings')
                editor.get_by_label('Require a password',exact=True).check()
                editor.get_by_label('New editor password',exact=True).fill(password)
                editor.get_by_label('Offer to open the client when creation finishes',exact=True).check()
                save()
                for width in (1440,820,390):
                    page.set_viewport_size({'width':width,'height':900})
                    target = editor.get_by_label('New editor password',exact=True)
                    target.focus()
                    target.scroll_into_view_if_needed()
                    try:
                        assert_page_width(page)
                    except AssertionError:
                        overflow = page.evaluate("""() => [...document.querySelectorAll('main *')].filter(e => {
                            const r=e.getBoundingClientRect();
                            return r.width && r.right>innerWidth+1;
                        }).map(e => [e.tagName,e.className,e.getAttribute('data-field'),Math.round(e.getBoundingClientRect().right),
                            e.innerText?.slice(0,38)]).slice(0,65)""")
                        page.screenshot(path=str(output / f'overflow-{width}.png'))
                        raise AssertionError(f'Creation form at {width}px overflows: {overflow}') from None
                    assert_action_groups(page)
                    box = target.bounding_box()
                    assert box and box['width'] > 0 and box['x'] >= 0 and box['x']+box['width'] <= width + 1
                    page.screenshot(path=str(output / f'creation-editor-{width}.png'))
                routes = review()
                assert 'OpenRouter' in json.dumps(routes['groups']) and 'Set the entered password' in json.dumps(routes['groups'])
                assert not first.exists()
                assert key not in page.locator('body').inner_text() and password not in page.locator('body').inner_text()
                # Exercise the native hosted reviewer without authenticating a real external service.
                button('Back to editing').click()
                button('Edit OpenRouter', models).click()
                enable = hosted.get_by_label('Enable OpenRouter', exact=True)
                expect(enable).to_be_checked()
                enable.press('Space')
                expect(button('Add OpenRouter', models)).to_have_count(0)
                expect(button('Add hosted provider…', models)).to_be_focused()
                save()
                reviewed = review()
                assert 'OpenRouter' not in json.dumps(reviewed['groups'])
                created = submit(names[0])
                assert first.is_dir() and PasswordHasher().verify(editor_settings.load(state / names[0])['password_hash'],password)
                (first / 'user work.txt').write_text('Preserve this new project.')
                results.append('New workspace and native private editor setup')
                nav = page.get_by_role('navigation',name='Main navigation')
                button('Sandboxes',nav).click()
                source_row = page.get_by_role('row').filter(has=page.get_by_text(names[0],exact=True))
                expect(source_row.get_by_role('button',name='Settings',exact=True)).to_be_enabled(timeout=30000)
                source_row.get_by_label('More actions for '+names[0]).click()
                page.get_by_role('menuitem',name='Copy settings',exact=True).click()
                second = root / 'independent-copy-workspace'
                second.mkdir()
                panel('folders')
                edit(names[1], second)
                editor = panel('editor-settings')
                expect(editor.get_by_label('Require a password',exact=True)).not_to_be_checked()
                editor.get_by_label('Offer to open the client when creation finishes',exact=True).uncheck()
                review()
                submit(names[1])
                assert not editor_settings.load(state / names[1])['password_hash']
                assert (first / 'user work.txt').read_text() == 'Preserve this new project.'
                results.append('Copy preserved prior workspace and isolated private editor preferences')

            dialog = details(created['id'])
            held = []
            page.route('**/api/creation/follow-up', lambda route:held.append(route))
            with page.expect_popup() as reserved:
                button('Open client',dialog).click()
            popup = reserved.value
            wait_activation_expired(page)
            assert len(held)==1 and popup.url=='about:blank'
            popup.goto('data:text/html,<title>Selected by user</title><p>Keep this page</p>')
            held.pop().continue_()
            expect(dialog.get_by_role('alert')).to_contain_text('closed or changed')
            assert not popup.is_closed() and popup.title()=='Selected by user'
            popup.close()
            lifecycle = []
            def refuse_open(route):
                lifecycle.append(route.request.post_data_json)
                route.fulfill(status=409,json={'error':'Synthetic Open check stopped before admission.'})
            page.route('**/lifecycle-review',refuse_open)
            with page.expect_popup() as another:
                button('Open client',dialog).click()
            remaining = another.value
            wait_activation_expired(page)
            held.pop().continue_()
            # Transfer to the App owner dismisses the modal so its progress and errors are actionable.
            expect(dialog).to_have_count(0)
            expect(page.get_by_text('Synthetic Open check stopped before admission.',exact=False).first).to_be_visible()
            assert len(lifecycle)==1 and remaining.is_closed()
            results.append('Open reserved during click, survived delayed preflight, preserved replaced tab')
            page.unroute('**/api/creation/follow-up')
            # These synthetic post-create choices exercise the receiving navigation guards.
            # Keep the completed native job and its recorded choices intact.
            saved_config = json.loads((state / names[0] / 'config.json').read_text())
            fixture_job = {field: created[field] for field in (
                'root', 'kind', 'name', 'instance', 'status', 'title', 'created', 'updated', 'steps')}
            fixture_job.update(id=uuid4().hex, invocation=uuid4().hex, setup_choices={
                action: manager_jobs.digest(manager_creation_followups._choice(saved_config, state / names[0], action))
                for action in ('models', 'ssh-generate')})
            store.put('jobs', fixture_job['id'], fixture_job)
            catalogue = []
            page.on('request', lambda request: catalogue.append(request.url)
                    if '/models/catalogue' in request.url or '/models/selection' in request.url else None)
            for action, endpoint, diagnostic in (
                ('Choose model', 'models', 'Open its current Models'),
                ('Set up SSH key', 'settings', 'Open its current Settings'),
            ):
                popup_dialog = details(fixture_job['id'])
                pattern = f'**/api/sandboxes/{names[0]}/{endpoint}'
                late = []
                page.route(pattern, lambda route: late.append(route))
                with page.expect_request(lambda request: request.url.endswith('/' + endpoint)):
                    button(action, popup_dialog).click()
                deadline = time.monotonic() + 15
                while not late:
                    assert time.monotonic() < deadline, f'{action} did not reach the held {endpoint} route'
                    page.wait_for_timeout(20)
                assert len(late) == 1, (action, [item.request.url for item in late])
                late[0].fulfill(json={'instance': 'f' * 32, 'sources': []})
                expect(popup_dialog).to_have_count(0)
                expect(page.get_by_text(diagnostic, exact=False).first).to_be_visible()
                page.unroute(pattern)
                if endpoint == 'models':
                    button('Jobs', nav).click()
            assert not catalogue, catalogue
            results.append('Replaced Models and SSH Settings were refused before adopting replacement data')
            for directory in ('drafts','jobs','reviews'):
                for path in (store.path / directory).glob('*.json'):
                    text = path.read_text()
                    assert key not in text and password not in text and '$argon2' not in text
            assert not errors, errors
        except BaseException:
            if not page.is_closed():
                page.screenshot(path=str(output/'failure.png'),full_page=True)
                (output/'failure.txt').write_text(page.locator('body').inner_text())
            raise
        finally:
            # Unfinished native jobs retain their exact fixture state for inspection and recovery.
            for name in ([] if followups_only else reversed(names)):
                if (state / name).is_dir() and any(row['name'] == name and row['status']=='succeeded' for row in store.list('jobs')):
                    subprocess.run([sys.executable,'-m','ai_sandbox_factory','--state-dir',str(state),'delete',name],
                                   cwd=ROOT,check=True,stdout=subprocess.DEVNULL)
    (output / 'result.json').write_text(json.dumps({'status':'passed','checks':results},indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--followups-only', action='store_true')
    args = parser.parse_args()
    check(args.output.resolve(), followups_only=args.followups_only)
