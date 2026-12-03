"""Installed FrostPi request tool against the production receiver, without accounts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from playwright.sync_api import expect

from ai_sandbox_factory import operations, request_access, sandbox, settings_requests


def prepare(root, image, resources):
    state = root / 'request-state' / ('editor-request-' + uuid4().hex[:12])
    state.mkdir(parents=True)
    config = {'name':state.name, 'engine':'podman', 'uid':1000, 'gid':1000,
              'workspace':str(root / 'workspace'), 'network':'unrestricted',
              'common':sandbox.common_profile(), 'options':{}, 'model_providers':[]}
    sandbox.write_json(state / 'config.json', config)
    (state / 'allowlist.txt').write_text('')
    # The editor container is removed before this ExitStack runs. A failed
    # preparation must also release its owned receiver and named volumes.
    resources.callback(request_access.forget, config, state)
    mounts = request_access.prepare(config, state, None, image)
    assert mounts, (state / 'settings-requests/availability.json').read_text()
    manifest = request_access.runtime(state, config) / 'settings-request.json'
    shutil.copyfile(manifest, root / 'runtime-config/settings-request.json')
    return state, mounts


def check(frame, send, inside, state, output):
    send('Factory settings request fixture')
    expect(frame.get_by_text('FACTORY SETTINGS REQUEST VERIFIED', exact=True)).to_be_visible(timeout=120000)
    manager = settings_requests.Requests(operations.Service(state.parent))
    current = manager.show(state.name)
    assert current['state'] == 'pending', current
    assert current['request']['intent'] == {'type':'add_destinations',
        'destinations':[{'host':'docs.example.test','port':443}]}, current
    assert json.loads(inside('sandbox-request','status'))['id'] == current['id']
    # Unrestricted networking already satisfies this request. Exercise the real
    # CLI's immutable review and exact approval, without an engine update stub.
    def cli(*args):
        result = subprocess.run([sys.executable,'-m','ai_sandbox_factory','--state-dir',str(state.parent),
                                 'requests',*args,'--json'],capture_output=True,text=True)
        assert result.returncode == 0, result.stderr or result.stdout
        return json.loads(result.stdout)
    review = cli('review',state.name,current['id'])
    assert review['ready'] and review['runtime_effect'] == 'none', review
    result = cli('approve',state.name,'--review',review['review_id'])
    assert result['state'] == 'already_satisfied', result
    send('Factory settings request status fixture')
    expect(frame.get_by_text('FACTORY SETTINGS STATUS VERIFIED', exact=True)).to_be_visible(timeout=120000)
    assert json.loads(inside('sandbox-request','status'))['state'] == 'already_satisfied'
    frame.page.screenshot(path=str(output / 'settings-request.png'))
    print('PASS installed FrostPi request tool submits to the production receiver with Browser off; '
          'the model observes host CLI approval and terminal status.',flush=True)
