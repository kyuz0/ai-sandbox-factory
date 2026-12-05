"""Installed FrostPi request tool against the production receiver, without accounts."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from playwright.sync_api import expect

from ai_sandbox_factory import operations, request_access, sandbox, settings_requests
from ai_sandbox_factory.containers.dev.shared import request_contract


def prepare(root, image, resources, container):
    state = root / 'request-state' / container.removeprefix(sandbox.RESOURCE_PREFIX)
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
    assert current['request']['version'] == request_contract.REQUEST_VERSION, current
    assert request_contract.intents(current['request']) == [{'type':'add_destinations',
        'destinations':[{'host':'docs.example.test','port':443}]}], current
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
    container = sandbox.names(json.loads((state/'config.json').read_text()))[0]
    original = subprocess.check_output(['podman','inspect','--format','{{.Id}}',container],text=True).strip()
    frame.page.evaluate('window.factoryInstallSentinel = "same editor"')
    def root_exec(*args):
        return subprocess.check_output(['podman','exec','--user','0:0',container,*args],text=True)
    def terminal(identifier):
        deadline = time.monotonic()+300
        while time.monotonic()<deadline:
            value = manager.show(state.name, identifier)
            if value['state'] not in ('pending','applying'):
                return value
            time.sleep(.2)
        raise AssertionError((value,(state/'browser-controls/job.log').read_text()))
    def approve():
        current = manager.show(state.name)
        assert current['request']['version'] == request_contract.REQUEST_VERSION, current
        assert request_contract.intents(current['request']) == [{'type':'install_system_packages','packages':['hello']}],current
        review = cli('review',state.name,current['id'])
        assert review['approve_label']=='Approve installation' and review['runtime_effect']=='install',review
        cli('approve',state.name,'--review',review['review_id'])
        return terminal(current['id'])
    # Deliberately point only this disposable container at an unavailable repo.
    # The host must retain the actual APT diagnostic, then permit a fresh retry.
    root_exec('sh','-c','printf \'Dir::Etc::sourcelist "/tmp/factory-request-sources"; Dir::Etc::sourceparts "-";\\n\' > /etc/apt/apt.conf.d/99factory-request-fixture; printf "deb http://127.0.0.1:19383/missing stable main\\n" > /tmp/factory-request-sources')
    send('Factory package request fixture')
    expect(frame.get_by_text('FACTORY PACKAGE REQUEST VERIFIED',exact=True)).to_be_visible(timeout=120000)
    inside('test','!','-x','/usr/bin/hello')
    failed = approve()
    assert failed['state']=='failed' and '127.0.0.1:19383' in failed.get('host_error',''),failed
    assert 'Connection refused' in failed['host_error'],failed
    assert frame.page.evaluate('window.factoryInstallSentinel')=='same editor'
    root_exec('rm','/etc/apt/apt.conf.d/99factory-request-fixture','/tmp/factory-request-sources')
    # APT's regex fallback must not turn a non-existent literal name into
    # installation of other packages that happen to match that expression.
    current=json.loads(inside('sandbox-request','submit','--stdin',input=json.dumps({'version':1,
        'intent':{'type':'install_system_packages','packages':['python3.']},'reason':'Synthetic exact-name validation.'})))
    review=cli('review',state.name,current['id'])
    cli('approve',state.name,'--review',review['review_id'])
    missing=terminal(current['id'])
    assert missing['state']=='failed' and 'Package python3. is unavailable' in missing.get('host_error',''),missing
    inside('test','!','-x','/usr/bin/hello')
    # The standalone client must submit the same package request using its
    # installed tool and managed hooks, rather than calling the helper directly.
    text = inside('pi','--no-session','--print','--provider','fixture','--model','fixture','Factory package request fixture')
    assert 'FACTORY PACKAGE REQUEST VERIFIED' in text,text
    applied = approve()
    assert applied['state']=='applied',applied
    assert inside('/usr/bin/hello')=='Hello, world!'
    text = inside('pi','--no-session','--print','--provider','fixture','--model','fixture','Factory package request status fixture')
    assert 'FACTORY PACKAGE STATUS VERIFIED' in text,text
    send('Factory package request status fixture')
    expect(frame.get_by_text('FACTORY PACKAGE STATUS VERIFIED',exact=True)).to_be_visible(timeout=120000)
    assert subprocess.check_output(['podman','inspect','--format','{{.Id}}',container],text=True).strip()==original
    assert frame.page.evaluate('window.factoryInstallSentinel')=='same editor'
    frame.page.screenshot(path=str(output/'package-request-applied.png'))
    print('PASS installed Pi and FrostPi submit package requests and observe host approval; real APT failure/retry installs hello without replacing the container or editor.',flush=True)
