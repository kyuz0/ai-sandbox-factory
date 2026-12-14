"""Exercise installed Factory and its shipped editor in native macOS Safari.

Requires Selenium and enabled Safari remote automation. All containers, models
and files belong to disposable fixtures; no account or paid inference is used.
"""
import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def find_chat(driver):
    from selenium.common.exceptions import NoSuchElementException, NoSuchFrameException, NoSuchWindowException, StaleElementReferenceException
    from selenium.webdriver.common.by import By
    def _find(d):
        """Enter each real frame from the top, without retained frame nodes.

        Safari can invalidate sibling element references after leaving a
        frame. Resolve the frame path anew for each document inspection.
        """
        pending = [()]
        try:
            while pending:
                path = pending.pop(0)
                d.switch_to.default_content()
                d.switch_to.frame(d.find_element(By.ID, 'editor'))
                for index in path:
                    d.switch_to.frame(d.find_elements(By.CSS_SELECTOR, 'iframe')[index])
                for selector in ('[aria-label="Message Pi"]', '.onboarding-view button[aria-label="New session"]',
                                 '.onboarding-actions button'):
                    for element in d.find_elements(By.CSS_SELECTOR, selector):
                        if element.is_displayed() and (element.get_attribute('aria-label') == 'Message Pi'
                                                       or element.accessible_name == 'New session'):
                            return element
                if len(path) < 4:
                    pending.extend((*path, index) for index, frame in enumerate(d.find_elements(By.CSS_SELECTOR, 'iframe'))
                                   if 'webWorkerExtensionHostIframe.html' not in (frame.get_attribute('src') or ''))
            return None
        except (NoSuchElementException, NoSuchFrameException, StaleElementReferenceException):
            return None
        except NoSuchWindowException:
            # Safari can report this for a frame replaced during reload while
            # its automation window remains open. A lost window is still fatal.
            if not d.window_handles:
                raise
            return None
    return _find(driver)


def chat_composer(driver, wait):
    from selenium.webdriver.common.by import By
    chat = wait.until(find_chat)
    if chat.get_attribute('aria-label') != 'Message Pi':
        assert chat.accessible_name == 'New session', chat.accessible_name
        chat.click()
    composer = wait.until(lambda d: (element if (element := find_chat(d)) and
        element.get_attribute('aria-label') == 'Message Pi' else False))
    wait.until(lambda d: d.find_element(By.CSS_SELECTOR,
               'button.session-heading .status-dot[aria-label="ready"]'))
    return composer


def send_chat(driver, wait, prompt, reply):
    from selenium.webdriver.common.by import By
    field = chat_composer(driver, wait)
    before = driver.find_element(By.TAG_NAME, 'body').text.count(reply)
    assert field.get_attribute('contenteditable') == 'true', 'The composer is not editable'
    lines = field.find_elements(By.CSS_SELECTOR, '.cm-line')
    assert lines, 'The composer has no rendered text lines'
    def draft_text():
        # CodeMirror renders its aria-hidden placeholder inside the empty line.
        # Inspect a copy so checking the draft never edits the live composer.
        return driver.execute_script('''const copy=arguments[0].cloneNode(true);
            for(const node of copy.querySelectorAll('.cm-placeholder'))node.remove();
            return [...copy.querySelectorAll('.cm-line')].map(node=>node.textContent).join(String.fromCharCode(10));''', field)
    assert not draft_text().strip(), 'The previous draft was not submitted'
    field.click()
    wait.until(lambda d: d.execute_script(
        'return arguments[0] === document.activeElement || arguments[0].contains(document.activeElement)', field))
    field.send_keys(prompt)
    wait.until(lambda d: draft_text().strip() == prompt)
    send = driver.find_element(By.CSS_SELECTOR, 'button[aria-label="Send to Pi"]')
    assert send.is_enabled(), 'The selected Pi process is not ready to accept this prompt'
    send.click()
    wait.until(lambda d: d.find_element(By.TAG_NAME, 'body').text.count(reply) > before)


def check_host_edits(driver, wait, workspace):
    """Observe an atomic host replacement in the actual editor."""
    from selenium.webdriver.common.by import By

    target = wait.until(lambda d: next((element for element in
        d.find_elements(By.CSS_SELECTOR, '[role="treeitem"]')
        if element.get_attribute('aria-label') == 'inside.txt'), None))
    target.click()
    wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, '.monaco-editor .view-line'))
    file = workspace / 'inside.txt'
    marker = 'MAC_HOST_EDIT_' + uuid.uuid4().hex
    temporary = file.with_suffix('.factory-test.new')
    temporary.write_text(marker + '\n')
    temporary.replace(file)
    wait.until(lambda d: marker in d.find_element(By.CSS_SELECTOR, '.monaco-editor .view-lines').text)


def check(image, output, factory):
    if platform.system() != 'Darwin':
        raise ValueError('Run this fixture on macOS with native Safari.')
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.safari.service import Service
    from selenium.webdriver.support.ui import WebDriverWait
    from ai_sandbox_factory import sandbox
    from browser_manager_creation import fixture_environment

    output.mkdir(parents=True, exist_ok=True)
    report = output / 'result.json'
    report.unlink(missing_ok=True)
    root = Path(tempfile.mkdtemp(prefix='factory-safari-'))
    state_root = root / 'state'
    names = ['safari-' + uuid.uuid4().hex[:10] for _ in range(2)]
    receipt = {'root': str(root), 'state_root': str(state_root), 'names': names, 'status': 'active'}
    recovery = output / 'fixture-recovery.json'
    recovery.write_text(json.dumps(receipt, indent=2) + '\n')
    checks = []
    environment = {**os.environ, **fixture_environment(root)}

    def passed(message):
        checks.append(message)
        print('PASS ' + message, flush=True)

    def cli(*args, input=None):
        result = subprocess.run([factory, '--state-dir', str(state_root), *args],
                                input=input, capture_output=True, text=True, env=environment,
                                **({'stdin': subprocess.DEVNULL} if input is None else {}))
        assert result.returncode == 0, result.stderr or result.stdout
        return result.stdout

    def engine(*args, input=None, check=True):
        result = subprocess.run(['podman', *args], input=input, capture_output=True, text=True,
                                **({'stdin': subprocess.DEVNULL} if input is None else {}))
        if check:
            assert result.returncode == 0, result.stderr or result.stdout
        return result

    driver = None
    try:
        engine('image', 'exists', image)
        urls, containers, workspaces = [], [], []
        for index, name in enumerate(names):
            workspace = root / ('workspace-' + str(index))
            workspace.mkdir()
            (workspace / 'keep.txt').write_text('Keep this project.\n')
            workspaces.append(workspace)
            cli('create', name, '--profile', 'base', '--workspace', str(workspace), '--engine', 'podman',
                '--network', 'unrestricted', '--editor', 'browser', '--browser', '--json')
            state = state_root / name
            config_file = state / 'config.json'
            config = json.loads(config_file.read_text())
            config['image_refs'] = {**config.get('image_refs', {}), 'workspace': image}
            config_file.write_text(json.dumps(config) + '\n')
            cli('editor', 'set', name, '--password-stdin', input=f'Safari-fixture-password-{index}\n')
            cli('up', name)
            container = sandbox.names(config)[0]
            inspected = json.loads(engine('inspect', container).stdout)[0]
            assert inspected['Config']['Labels'][sandbox.LABEL] == name
            containers.append(container)
            inside = lambda *args, **kwargs: engine('exec', '-i', container, *args, **kwargs)
            inside('python3', '-c', "from pathlib import Path; p=Path('/workspace/inside.txt'); "
                   "p.write_text('Written inside the real sandbox.\\n'); print(p.read_text())")
            assert (workspace / 'inside.txt').read_text() == 'Written inside the real sandbox.\n'
            inside('sh', '-c', "printf 'Preserved private home' > /home/node/safari-home.txt")
            if index == 0:
                for filename in ('frostpi_model.mjs', 'frostpi_subagent_model.mjs'):
                    engine('cp', str(Path(__file__).with_name(filename)), container + ':/tmp/' + filename)
                inside('python3', '-c', """import json
from pathlib import Path
root = Path('/home/node/.pi/agent')
model = {'id':'fixture','name':'Safari fixture','reasoning':False,'input':['text','image'],
         'contextWindow':131072,'maxTokens':8192,'cost':dict.fromkeys(('input','output','cacheRead','cacheWrite'),0)}
(root/'models.json').write_text(json.dumps({'providers':{'fixture':{'api':'openai-completions',
    'baseUrl':'http://127.0.0.1:19381/v1','apiKey':'fixture-only','models':[model]}}}))
path = root/'settings.json'
settings = json.loads(path.read_text())
settings.update(defaultProvider='fixture', defaultModel='fixture')
path.write_text(json.dumps(settings))
""")
                engine('exec', '-d', container, 'sh', '-c',
                       'node /tmp/frostpi_model.mjs > /tmp/safari-model.log 2>&1')
                inside('python3', '-c', """import socket,time
deadline = time.monotonic() + 30
while True:
    try:
        with socket.create_connection(('127.0.0.1',19381),timeout=1):break
    except OSError:
        if time.monotonic() >= deadline:raise
        time.sleep(.05)
""")
                # A real Pi process must discover and use the configured model.
                reply = inside('pi', '--print', '--no-session', '--provider', 'fixture',
                               '--model', 'fixture', 'Factory chat Safari CLI').stdout
                assert 'CHAT REPLY Safari CLI' in reply, reply
            opened = cli('browser-editor', name, '--background', '--no-open')
            match = re.search(r'^Sandbox toolbar: (http\S+)', opened, re.M)
            assert match, 'Installed browser-editor did not return its toolbar link'
            urls.append(match.group(1))
        passed('installed CLI created two real sandboxes; container writes reached their host projects; Pi CLI replied')

        driver = webdriver.Safari(service=Service(executable_path='/usr/bin/safaridriver'))
        driver.set_window_size(1440, 1000)
        wait = WebDriverWait(driver, 120)
        editor_urls, cookies = [], []
        for index, toolbar_url in enumerate(urls):
            driver.get(toolbar_url)
            wait.until(lambda d: d.find_element(By.ID, 'editor').get_attribute('src'))
            driver.switch_to.frame(driver.find_element(By.ID, 'editor'))
            wait.until(lambda d: d.find_element(By.CSS_SELECTOR, 'input[type=password]').is_displayed())
            # No authenticated cookie may arrive from the other sandbox.
            assert not driver.get_cookies(), 'Another sandbox supplied this editor login cookie'
            password = driver.find_element(By.CSS_SELECTOR, 'input[type=password]')
            password.click()
            password.send_keys(f'Safari-fixture-password-{index}')
            assert password.get_attribute('value') == f'Safari-fixture-password-{index}', 'Safari did not enter the login password'
            driver.find_element(By.CSS_SELECTOR, 'form button, form input[type=submit]').click()
            wait.until(lambda d: d.find_element(By.CSS_SELECTOR, '.monaco-workbench').is_displayed())
            editor_urls.append(driver.execute_script('return location.href'))
            current = driver.get_cookies()
            assert current, 'Password login did not set an editor cookie'
            cookies.append(current)
            driver.save_screenshot(str(output / f'authenticated-editor-{index}.png'))
            driver.switch_to.default_content()
        assert urlsplit(editor_urls[0]).hostname != urlsplit(editor_urls[1]).hostname
        assert {row['value'] for row in cookies[0]}.isdisjoint(row['value'] for row in cookies[1])
        passed('native Safari authenticated both shipped editors on distinct hosts without sharing login cookies')

        # Pairing codes are single-use; returning to a sandbox needs a fresh
        # public Open result, just as opening it again from Factory does.
        reopened = cli('browser-editor', names[0], '--background', '--no-open')
        driver.get(re.search(r'^Sandbox toolbar: (http\S+)', reopened, re.M).group(1))
        wait.until(lambda d: d.find_element(By.ID, 'editor').get_attribute('src'))
        driver.switch_to.frame(driver.find_element(By.ID, 'editor'))
        wait.until(lambda d: d.find_element(By.CSS_SELECTOR, '.monaco-workbench').is_displayed())

        send_chat(driver, wait, 'Factory chat Safari', 'CHAT REPLY Safari')
        passed('Safari loaded the real FrostPi webview and completed a Pi model turn')
        driver.switch_to.default_content()
        driver.switch_to.frame(driver.find_element(By.ID, 'editor'))
        check_host_edits(driver, wait, workspaces[0])
        passed('atomic host edits appeared in the open Safari editor')
        send_chat(driver, wait, 'Capture the Factory browser fixture.', 'FACTORY TOOL IMAGE REACHED MODEL')
        driver.save_screenshot(str(output / 'frostpi-browser-tool.png'))
        passed('Safari Pi turn ran the real sandbox browser tool and sent its screenshot back to the model')

        driver.refresh()
        wait.until(find_chat)
        wait.until(lambda d: 'FACTORY TOOL IMAGE REACHED MODEL' in d.find_element(By.TAG_NAME, 'body').text)
        passed('Safari reload retained the authenticated editor and saved conversation')
        driver.switch_to.default_content()
        before = editor_urls[0]
        cli('browser-editor', names[0], '--stop')
        reopened = cli('browser-editor', names[0], '--background', '--no-open')
        url = re.search(r'^Sandbox toolbar: (http\S+)', reopened, re.M).group(1)
        driver.get(url)
        wait.until(lambda d: d.find_element(By.ID, 'editor').get_attribute('src'))
        driver.switch_to.frame(driver.find_element(By.ID, 'editor'))
        wait.until(lambda d: d.find_element(By.CSS_SELECTOR, '.monaco-workbench').is_displayed())
        assert urlsplit(driver.execute_script('return location.href')).netloc == urlsplit(before).netloc
        assert engine('exec', containers[0], 'cat', '/home/node/safari-home.txt').stdout == 'Preserved private home'
        passed('detached editor reopened on its saved origin with login and private home preserved')
        driver.quit()
        driver = None
        for name, workspace in zip(names, workspaces):
            cli('down', name)
            cli('delete', name)
            assert (workspace / 'keep.txt').read_text() == 'Keep this project.\n'
            assert not engine('ps', '-aq', '--filter', 'label=' + sandbox.LABEL + '=' + name).stdout.strip()
            assert not engine('volume', 'ls', '-q', '--filter', 'label=' + sandbox.LABEL + '=' + name).stdout.strip()
        passed('public Stop and Delete removed only fixture resources and preserved both projects')
        report.write_text(json.dumps({'status': 'passed', 'browser': 'native Safari', 'checks': checks}, indent=2) + '\n')
        shutil.rmtree(root)
        recovery.write_text(json.dumps({**receipt, 'status': 'removed'}, indent=2) + '\n')
    except BaseException:
        recovery.write_text(json.dumps({**receipt, 'status': 'retained', 'completed_checks': checks}, indent=2) + '\n')
        if driver:
            with suppress(Exception):
                driver.save_screenshot(str(output / 'failure.png'))
                (output / 'failure-document.json').write_text(json.dumps({
                    'location': driver.execute_script('return location.href.split("#")[0]'),
                    'text': driver.find_element(By.TAG_NAME, 'body').text,
                    'cookies': [{key: row.get(key) for key in ('name', 'domain', 'path', 'secure', 'httpOnly')}
                                for row in driver.get_cookies()],
                }, indent=2) + '\n')
        raise
    finally:
        if driver:
            if sys.exc_info()[0] is not None:
                with suppress(Exception):
                    driver.quit()
            else:
                driver.quit()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--factory', default=shutil.which('ai-sandbox-factory'))
    args = parser.parse_args()
    if not args.factory:
        parser.error('Install Factory before running this fixture.')
    check(args.image, args.output.resolve(), args.factory)
