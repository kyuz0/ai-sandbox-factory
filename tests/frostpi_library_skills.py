"""Check native Library snapshots in shipped Pi and the actual FrostPi webview."""
import json
import time

from playwright.sync_api import expect

from frostpi_subagents import fixture_rpc, rpc_result


def check(page, frame, send, inside, root_inside, container, output):
    manifest = '/opt/sandbox/extra-resources.json'
    original = inside('cat', manifest)
    baked = json.loads(original)
    initial = ['/opt/extra-skills/library-first', '/opt/extra-skills/library-second']
    assert all(path in baked['skills'] for path in initial), baked
    # This independent user registration must survive every managed refresh.
    inside('python3', '-c', '''
import json
from pathlib import Path
skill = Path('/tmp/library-user-skill')
skill.mkdir()
(skill / 'SKILL.md').write_text('---\\nname: library-user-kept\\ndescription: Synthetic user-owned skill.\\n---\\nKeep the independent skill body.\\n')
path = Path('/home/node/.pi/agent/settings.json')
settings = json.loads(path.read_text())
settings.setdefault('skills', []).append(str(skill))
path.write_text(json.dumps(settings))
''')

    def restart():
        def processes():
            return {line.split()[0] for line in inside('ps', '-eo', 'pid,comm,args').splitlines()
                    if len(line.split()) > 2 and (line.split()[1] == 'pi' or '--mode rpc' in line)}
        before = processes()
        assert before, 'The browser Pi process was not running'
        frame.get_by_role('button', name='Session actions', exact=True).click()
        frame.locator('.session-menu button').filter(has_text='Restart Pi process').click()
        deadline = time.monotonic() + 45
        while True:
            current = processes()
            if current and current.isdisjoint(before):
                break
            assert time.monotonic() < deadline, f'Browser Pi process did not restart: {before}, {current}'
            page.wait_for_timeout(100)
        expect(frame.locator('button.session-heading .status-dot')).to_have_attribute('aria-label', 'ready', timeout=45000)

    try:
        for phase, selected in [('BOTH', initial), ('REMOVED', initial[1:]), ('RESTORED', initial)]:
            if phase != 'BOTH':
                candidate = {**baked, 'skills': [path for path in baked['skills'] if path not in initial] + selected}
                root_inside('python3', '-c', 'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])', manifest, json.dumps(candidate))
                inside('python3', '/usr/local/lib/sandbox-bootstrap.py')
            restart()
            settings = json.loads(inside('cat', '/home/node/.pi/agent/settings.json'))
            assert '/tmp/library-user-skill' in settings['skills'], settings
            assert all((path in settings['skills']) == (path in selected) for path in initial), settings
            with fixture_rpc(container, output, 'library-skills-cli-' + phase.lower(), session='/tmp/library-skills-cli.jsonl') as (send_cli, until):
                send_cli(type='get_commands', id='library-commands')
                reply = until(lambda event: event.get('id') == 'library-commands' and event.get('type') == 'response')
                assert reply.get('success'), reply
                names = {row['name'].removeprefix('skill:') for row in reply['data']['commands'] if row['source'] == 'skill'}
                assert {'library-user-kept', *[path.rsplit('/', 1)[-1] for path in selected]} <= names, names
                if phase == 'REMOVED':
                    assert 'library-first' not in names, names
                marker = f'FACTORY LIBRARY SKILLS CLI {phase} VERIFIED'
                send_cli(type='prompt', message=f'Factory Library skills fixture CLI {phase}')
                until(rpc_result(marker))
                until(lambda event: event.get('type') == 'agent_settled')
            send(f'Factory Library skills fixture WEB {phase}')
            expect(frame.get_by_text(f'FACTORY LIBRARY SKILLS WEB {phase} VERIFIED', exact=True)).to_be_visible(timeout=30000)
        page.screenshot(path=str(output / 'library-skills.png'))
        print('PASS Shipped Pi and FrostPi load native Library snapshots, refresh removal/restoration, preserve unrelated skills and resume both saved conversations.', flush=True)
    finally:
        root_inside('python3', '-c', 'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])', manifest, original)
