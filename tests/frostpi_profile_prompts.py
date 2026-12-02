"""Check prompt registration and retry in the fresh fixture's running Pi container."""
import json
from pathlib import Path
import subprocess
import tempfile


def check_profile_prompts(inside, root, manifest):
    agent = '/home/node/.pi/agent'
    settings = f'{agent}/settings.json'
    ownership = f'{agent}/sandbox-resources.json'
    bootstrap = ('python3', '/usr/local/lib/sandbox-bootstrap.py')
    private = inside('mktemp', '-d')
    personal = f'{private}/factory-personal-fixture.md'

    def check_commands(expected):
        output = inside('pi', '--mode', 'rpc', '--no-session', timeout=90,
                        input='{"type":"get_commands","id":"profile-prompts"}\n')
        responses = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
        receipt = next((event for event in responses if event.get('id') == 'profile-prompts'), None)
        assert receipt and receipt.get('success'), output
        names = {row['name'] for row in receipt['data']['commands'] if row['source'] == 'prompt'}
        assert names & {'factory-personal-fixture', 'factory-retired-fixture'} == expected, names

    with tempfile.TemporaryDirectory(dir=root / 'runtime-config') as folder:
        prompt = Path(folder) / 'factory-retired-fixture.md'
        prompt.write_text('A profile-supplied prompt.\n')
        owned = f'/opt/pi-security/config/{prompt.parent.name}/{prompt.name}'
        inside('cp', '-p', settings, ownership, private)
        try:
            inside('tee', personal, input='A user-supplied prompt.\n')
            initial = json.loads(inside('cat', settings))
            initial.setdefault('prompts', []).append(personal)
            inside('tee', settings, input=json.dumps(initial))
            manifest.write_text(json.dumps({'prompts': [owned]}))
            inside(*bootstrap)
            both = {'factory-personal-fixture', 'factory-retired-fixture'}
            check_commands(both)
            assert owned in json.loads(inside('cat', ownership))['prompts']
            before = inside('sha256sum', settings, ownership)

            manifest.write_text('{}')
            mode = inside('stat', '-c', '%a', agent)
            inside('chmod', '500', agent)
            try:
                inside(*bootstrap, stderr=subprocess.STDOUT)
            except subprocess.CalledProcessError as error:
                assert 'PermissionError' in error.output and f'{agent}/.settings.json-' in error.output, error.output
            else:
                raise AssertionError('Bootstrap unexpectedly published settings in the read-only Pi agent directory')
            finally:
                inside('chmod', mode, agent)
            after = inside('sha256sum', settings, ownership)
            assert after == before, f'Failed registration changed persisted files:\n{before}\n{after}'
            check_commands(both)

            inside(*bootstrap)
            check_commands({'factory-personal-fixture'})
            assert owned not in json.loads(inside('cat', ownership))['prompts']
            inside('test', '-f', owned)
        finally:
            manifest.write_text('{}')
            inside('cp', '-p', f'{private}/settings.json', f'{private}/sandbox-resources.json', agent)
            inside('rm', '-r', private)
    print('PASS Pi keeps the personal prompt and retires the profile prompt after a failed registration and retry.')
