"""Real browser Web Search and Skills flows, using the owned toolbar fixture."""
import json
from pathlib import Path
import subprocess
import sys

from playwright.sync_api import Error, expect
from ai_sandbox_factory import browser_editor, browser_shell, sandbox
from browser_editor_lifecycle import request
from browser_command_palette import accept_selected_command
from browser_settings_jobs import expect_completion
from browser_geometry import visible_box


def exercise_features(state,page,section,apply,editor,cookie,output,chat,passed):
    def saved():
        return json.loads((state / 'config.json').read_text())
    def current_container():
        return browser_editor.runtime(state)['container']
    def read(path):
        return subprocess.check_output(['podman','exec',sandbox.names(saved())[0],'cat',path],text=True)
    def check_search_tools(enabled, *, installed=True):
        container = current_container()
        fixture = Path(__file__).with_name('check_pi_web_tools.mjs')
        target = '/tmp/check_pi_web_tools.mjs'
        subprocess.run(['podman','exec','-i',container,'tee',target],
            input=fixture.read_text(),text=True,stdout=subprocess.DEVNULL,check=True)
        result = subprocess.run(['podman','exec','--env','HOME=/home/node',
            '--workdir','/workspace',container,'pi','--mode','rpc','--no-session','-e',target],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=60)
        assert result.returncode == 0,result.stdout
        inventories = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"webTools":')]
        tools = (['fetch_content','get_search_content'] if installed else []) + (['source_check','web_search'] if enabled else [])
        assert inventories == [{'webTools':tools,'websearch':enabled}],result.stdout
    def connected(*, reload_client=False):
        assert browser_editor.runtime(state)['url'] == editor
        assert request(editor,headers={'Cookie':cookie})[0] == 200
        page.frame_locator('#editor').locator('.monaco-workbench').wait_for(timeout=120000)
        if page.locator('#close').is_visible():page.locator('#close').click()
        if reload_client:
            # Key-only updates preserve the container. Reload the actual editor
            # to prove FrostPi can start Pi with the newly generated settings.
            frame = page.frame_locator('#editor')
            previous = page.frames[1].evaluate('performance.timeOrigin')
            frame.locator('.monaco-workbench').click(position={'x':600,'y':400})
            page.keyboard.press('Control+Shift+p')
            frame.locator('.quick-input-widget input').fill('>Developer: Reload Window')
            def reloaded():
                try:
                    return page.frames[1].evaluate('performance.timeOrigin') != previous
                except Error as error:
                    if 'Execution context was destroyed' in str(error):
                        return False
                    raise
            accept_selected_command(page, frame, 'Developer: Reload Window', reloaded)
            page.frames[1].wait_for_function('value => performance.timeOrigin !== value',arg=previous,timeout=120000)
            frame.locator('.monaco-workbench').wait_for(timeout=120000)
        chat()
    def provider(name):
        section('web-search')
        if not page.locator(f'[data-connector="search-provider:{name}"]').count():
            page.locator('[data-connector="search-add"]').click()
        page.locator(f'[data-connector="search-provider:{name}"]').click()
    section('web-search')
    expect(page.locator('#enabled')).not_to_be_checked()
    check_search_tools(False,installed=False)
    page.locator('#enabled').check()
    page.screenshot(path=str(output/'web-search-draft.png'))
    apply('Web Search updated.')
    assert saved()['options']['web_access']['enabled']
    connected()
    runtime=json.loads(read('/home/node/.pi/agent/web-search.json'))
    assert runtime['webSearch']['allowedProviders'] == ['exa'],runtime
    passed('Pi Web Search enables through the real browser worker; runtime Exa selection and original editor URL match')

    provider('brave')
    page.locator('#api_key').fill('synthetic-brave-one')
    page.locator('#apply').click()
    expect(page.locator('#review')).to_be_visible()
    assert 'synthetic-brave-one' not in page.locator('#review').inner_text()
    page.screenshot(path=str(output/'provider-review.png'))
    page.locator('#apply').click()
    expect_completion(page,'Web Search updated.')
    connected()
    assert saved()['options']['web_access']['providers']['brave']['has_key']
    assert 'synthetic-brave-one' in read('/home/node/.pi/agent/web-search.json')
    before=current_container()
    provider('brave')
    expect(page.locator('#api_key')).to_have_value('')
    page.locator('#api_key').fill('synthetic-brave-two')
    blocker='/home/node/.pi/agent/sandbox-web-keys.new'
    subprocess.run(['podman','exec',sandbox.names(saved())[0],'mkdir',blocker],check=True)
    page.locator('#apply').click()
    expect(page.locator('#review')).to_be_visible()
    page.locator('#apply').click()
    expect(page.locator('#status')).to_contain_text('failed',timeout=60000)
    assert 'synthetic-brave' not in page.locator('#status').inner_text()
    assert current_container() == before
    assert 'synthetic-brave-one' in read('/home/node/.pi/agent/web-search.json')
    subprocess.run(['podman','exec',sandbox.names(saved())[0],'rmdir',blocker],check=True)
    apply('Web Search updated.')
    assert current_container() == before
    connected()
    assert 'synthetic-brave-two' in read('/home/node/.pi/agent/web-search.json')
    assert 'synthetic-brave-one' not in read('/home/node/.pi/agent/web-search.json')
    section('web-search')
    page.locator('#search_mode').select_option('brave')
    apply('Web Search updated.')
    runtime=json.loads(read('/home/node/.pi/agent/web-search.json'))
    assert runtime['webSearch']['allowedProviders'] == ['brave'],runtime
    assert runtime['provider'] == 'brave'
    passed('provider add, masked review, actual key-write failure/retry, key-only rotation without replacement and Only Brave reach the installed search configuration')

    provider('brave')
    before=current_container()
    page.locator('#remove_key').check()
    apply('Web Search updated.')
    assert current_container() == before
    assert not saved()['options']['web_access']['providers']['brave']['has_key']
    assert 'synthetic-brave-two' not in read('/home/node/.pi/agent/web-search.json')
    assert 'synthetic-brave-two' not in read('/home/node/.pi/agent/sandbox-web-keys.json')
    runtime=json.loads(read('/home/node/.pi/agent/web-search.json'))
    assert runtime['webSearch'] == {'enabled':False},runtime
    assert runtime['commands']['websearch'] == {'enabled':False},runtime
    assert saved()['options']['web_access']['mode'] == 'brave'
    check_search_tools(False)
    connected(reload_client=True)
    provider('brave')
    page.locator('#api_key').fill('synthetic-brave-remove')
    apply('Web Search updated.')
    assert current_container() == before
    runtime=json.loads(read('/home/node/.pi/agent/web-search.json'))
    assert runtime['webSearch'] == {'allowedProviders':['brave']},runtime
    assert 'commands' not in runtime,runtime
    check_search_tools(True)
    connected(reload_client=True)
    provider('brave')
    page.locator('#included').uncheck()
    apply('Web Search updated.')
    assert saved()['options']['web_access']['mode'] == 'auto'
    assert 'brave' not in saved()['options']['web_access']['providers']
    assert 'synthetic-brave-remove' not in read('/home/node/.pi/agent/sandbox-web-keys.json')
    passed('removing a search key and provider updates actual private state and resets Only mode to Automatic fallback')

    provider('openai')
    page.locator('#api_key').fill('synthetic-endpoint-old')
    apply('Web Search updated.');connected()
    provider('openai')
    page.locator('#endpoint').fill('https://api.openai.com/v1/responses')
    page.locator('#api_key').fill('synthetic-endpoint-new')
    apply('Web Search updated.');connected()
    vault=read('/home/node/.pi/agent/sandbox-web-keys.json')
    assert 'synthetic-endpoint-old' not in vault and 'synthetic-endpoint-new' in vault
    provider('openai');page.locator('#included').uncheck();apply('Web Search updated.');connected()
    assert 'synthetic-endpoint-new' not in read('/home/node/.pi/agent/sandbox-web-keys.json')
    passed('endpoint changes remove the old bound key and install only the explicitly entered replacement')

    source=state.parent.parent / 'skills-source';source.mkdir()
    (source / 'SKILL.md').write_text('---\nname: toolbar-example\ndescription: A synthetic toolbar skill\n---\nUse this example skill.\n')
    section('skills')
    page.locator('[data-connector="skills-source"]').click()
    page.locator('#source').fill(str(source))
    page.locator('#section-action').click()
    expect(page.locator('#section-title')).to_have_text('Choose skills to add',timeout=120000)
    expect(page.locator('#apply')).to_be_disabled()
    page.locator('#selected input[type=checkbox]').check()
    page.screenshot(path=str(output/'skill-discovery.png'))
    apply('Skills added to this sandbox and its skill library.')
    connected()
    assert [row['name'] for row in saved()['extra_skills']] == ['toolbar-example']
    assert 'Use this example skill.' in read('/opt/extra-skills/toolbar-example/SKILL.md')
    assert 'toolbar-example' in read('/opt/sandbox/extra-resources.json')
    section('skills')
    page.screenshot(path=str(output/'skills-installed.png'))
    (source / 'SKILL.md').write_text((source / 'SKILL.md').read_text() + 'Updated example skill.\n')
    page.locator('[data-connector="skills-source"]').click()
    page.locator('#source').fill(str(source))
    page.locator('#section-action').click()
    expect(page.locator('#section-title')).to_have_text('Choose skills to add',timeout=120000)
    page.locator('#selected input[type=checkbox]').check()
    page.locator('#apply').click()
    expect(page.locator('#effect')).to_contain_text('Replaces the installed versions of: toolbar-example.')
    page.locator('#apply').click()
    expect_completion(page,'Skills added to this sandbox and its skill library.')
    connected()
    assert len(saved()['extra_skills']) == 1
    assert 'Updated example skill.' in read('/opt/extra-skills/toolbar-example/SKILL.md')
    section('skills')
    page.locator('#selected input[type=checkbox]').uncheck()
    apply('Skills updated.')
    assert saved()['extra_skills'] == []
    connected()
    resources=subprocess.check_output(['podman','exec',sandbox.names(saved())[0],'python3','-c',
        'from pathlib import Path; p=Path("/opt/sandbox/extra-resources.json"); print(p.read_text() if p.exists() else "{}")'],text=True)
    assert 'toolbar-example' not in resources,resources
    absent=subprocess.run(['podman','exec',sandbox.names(saved())[0],'test','-e',
                           '/opt/extra-skills/toolbar-example/SKILL.md'])
    assert absent.returncode == 1,'Removed skill files remain in the current container'
    passed('real skill discovery/import, reviewed version update, actual installed files, FrostPi reconnect and skill removal')

    for width,height in ((1440,900),(390,844),(320,568)):
        page.set_viewport_size(dict(width=width,height=height))
        for name in ('web-search','skills'):
            section(name)
            page.screenshot(path=str(output/f'{width}-{name}.png'))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for control in ('#close','#cancel','#apply'):
                box=visible_box(page.locator(control))
                assert box and box['x'] >= 0 and box['y']+box['height'] <= height,(control,box)
        page.locator('#close').click()
        if page.locator('#toolbar').is_visible():page.locator('#handle').click()
        handle=page.locator('#handle')
        box=visible_box(handle)
        assert box['height'] >= 16 and box['width'] >= 80,box
        page.mouse.move(0,height/2)
        handle.evaluate('node=>node.blur()')
        expect(handle).not_to_have_css('border-bottom-color','rgb(242, 181, 68)')
        before=handle.evaluate('node=>getComputedStyle(node).borderBottomColor')
        handle.hover()
        expect(handle).to_have_css('border-bottom-color','rgb(242, 181, 68)')
        expect(page.locator('#toolbar')).to_be_hidden()
        assert before != handle.evaluate('node=>getComputedStyle(node).borderBottomColor')
        page.screenshot(path=str(output/f'{width}-handle-hover.png'))
        handle.focus();page.keyboard.press('Enter')
        expect(page.locator('#toolbar')).to_be_visible()
        page.keyboard.press('Escape')
    passed('desktop/narrow layouts, larger non-overlapping tab, hover feedback without accidental expansion and keyboard toggle')
