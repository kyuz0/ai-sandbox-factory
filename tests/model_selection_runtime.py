"""Reviewed default-model selection with the installed Pi runtime and no network."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import operation_locks


def engine_worker(engine, name, directory):
    """Run the actual engine binary with the production ownership handoff."""
    with operation_locks.sandbox(name, 'test an owned model RPC for'):
        child = subprocess.Popen([engine, 'exec', name, 'node', '-e', '''
            const fs=require('node:fs');
            const descriptors=fs.readdirSync('/proc/self/fd').flatMap(fd=>{
                try {return [fs.readlinkSync('/proc/self/fd/'+fd)];} catch {return [];}
            });
            fs.writeFileSync('/tmp/model-rpc-entered', JSON.stringify({descriptors,
                handoff:Object.hasOwn(process.env,'AI_SANDBOX_FACTORY_OPERATION_LOCK')}));
            const fd=fs.openSync('/tmp/model-rpc-gate','r'), buffer=Buffer.alloc(1);
            if(fs.readSync(fd,buffer,0,1,null)!==1) throw Error('RPC gate was not released');
            fs.writeFileSync('/tmp/model-rpc-completed','completed');
            process.stdout.on('error',()=>process.exit(0));
            process.stdout.write('synthetic-reply'.repeat(8192));
        '''], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            **operation_locks.engine_child(name))
        (directory / 'engine-pid').write_text(str(child.pid))
        stdout, stderr = child.communicate()
        if child.returncode:
            raise AssertionError(f'Owned engine RPC exited {child.returncode}: {stderr.decode(errors="replace")}')
        assert stdout.startswith(b'synthetic-reply')


def engine_ownership(engine, name):
    def run(*args):
        result = subprocess.run([engine, 'exec', name, *args], capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(f'Owned engine fixture exited {result.returncode}: {result.stderr}')
        return result.stdout
    def wait_for(predicate, message):
        deadline = time.monotonic() + 30
        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError(message)
            time.sleep(.02)
    for kill_supervisor in (False, True):
        run('sh', '-c', 'rm -f /tmp/model-rpc-entered /tmp/model-rpc-completed /tmp/model-rpc-gate && mkfifo /tmp/model-rpc-gate')
        with tempfile.TemporaryDirectory(prefix='factory-model-rpc-') as temporary:
            directory = Path(temporary)
            worker = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker', engine, name, str(directory)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                wait_for(lambda: (directory / 'engine-pid').exists() or worker.poll() is not None, 'Engine RPC did not start')
                assert worker.poll() is None, worker.communicate()[1].decode(errors='replace')
                def entered():
                    return run('node', '-e', "console.log(require('node:fs').existsSync('/tmp/model-rpc-entered'))").strip() == 'true'
                wait_for(entered, 'Container RPC did not reach its gate')
                observed = json.loads(run('cat', '/tmp/model-rpc-entered'))
                assert not observed['handoff'], 'Factory reentry environment reached the container'
                assert not any('operation-' in fd and fd.endswith('.lock') for fd in observed['descriptors']), observed
                engine_pid = int((directory / 'engine-pid').read_text())
                lock_path = operation_locks._path('sandbox:' + name)
                # Linux Podman is the exercised host; inspect its real process,
                # independently of the gated container and synthetic worker.
                assert any(os.path.samefile(fd, lock_path) for fd in Path(f'/proc/{engine_pid}/fd').iterdir()
                           if fd.exists()), 'The actual engine process did not retain the lifecycle descriptor'
                assert operation_locks.in_use(name)
                if kill_supervisor:
                    worker.kill()
                    worker.communicate(timeout=30)
                    assert operation_locks.in_use(name), 'Worker death released ownership while the engine RPC was gated'
                run('node', '-e', "const fs=require('node:fs');fs.writeFileSync('/tmp/model-rpc-gate','1')")
                if not kill_supervisor:
                    stdout, stderr = worker.communicate(timeout=30)
                    assert worker.returncode == 0, stderr.decode(errors='replace')
                wait_for(lambda: not operation_locks.in_use(name), 'Engine completion retained the lifecycle lock')
                assert run('cat', '/tmp/model-rpc-completed') == 'completed'
            finally:
                # O_RDWR opens a FIFO without waiting for a reader during cleanup.
                run('node', '-e', "const fs=require('node:fs');const fd=fs.openSync('/tmp/model-rpc-gate','r+');fs.writeSync(fd,'1');fs.closeSync(fd)")
                if worker.poll() is None:
                    worker.kill()
                worker.communicate(timeout=30)
                wait_for(lambda: not operation_locks.in_use(name), 'Owned RPC did not finish during cleanup')


def check(engine, image):
    name = 'manager-model-selection-' + uuid.uuid4().hex[:10]
    script = (ROOT / 'ai_sandbox_factory/providers/hosted-models.mjs').read_text()
    def run(*args, **kwargs):
        return subprocess.run([engine, *args], capture_output=True, text=True, **kwargs)
    started = run('run', '-d', '--network', 'none', '--tmpfs', '/workspace:rw,mode=1777',
                  '--name', name, '--entrypoint', 'sleep', image, 'infinity')
    if started.returncode:
        raise AssertionError(f'Cannot start private model fixture (exit {started.returncode}): {started.stderr}')
    try:
        engine_ownership(engine, name)
        model = {'id': 'synthetic-model', 'name': 'Synthetic model', 'reasoning': False, 'input': ['text'],
                 'contextWindow': 8192, 'maxTokens': 1024,
                 'cost': {'input': 0, 'output': 0, 'cacheRead': 0, 'cacheWrite': 0}}
        definition = {'baseUrl': 'http://127.0.0.1:19431/r/local-18080/v1', 'apiKey': 'factory-inference',
                      'api': 'openai-completions', 'models': [model]}
        prefix = """
            const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
            const dir = process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), '.pi/agent');
            fs.mkdirSync(dir, {recursive:true});
            const definition = JSON.parse(process.argv[1]);
            fs.writeFileSync(path.join(dir, 'models.json'), JSON.stringify({providers: {
                'synthetic-provider': definition, azure:definition, 'amazon-bedrock':definition, openrouter:definition}}));
            fs.writeFileSync(path.join(dir, 'models.json.local-lab-state.json'), JSON.stringify({version:1, entries: {
                'synthetic-provider': {endpoint:'http://local-model.internal:18080', generated:definition}}}));
            fs.writeFileSync(path.join(dir, 'settings.json'), '{}');
            fs.writeFileSync(path.join(dir, 'auth.json'), JSON.stringify({azure:{type:'api_key', key:'factory-inference'}, openrouter:{type:'api_key', key:'factory-inference'}}));
            fs.mkdirSync('/workspace/.pi', {recursive:true});
            fs.writeFileSync('/workspace/.pi/settings.json', JSON.stringify({defaultProvider:'project-provider', defaultModel:'project-pinned'}));
        """
        setup = run('exec', name, 'node', '-e', prefix, json.dumps(definition))
        if setup.returncode:
            raise AssertionError(f'Cannot prepare synthetic model metadata: {setup.stderr}')
        def request(value, *, failure=None):
            reply = run('exec', '-i', name, 'node', '--input-type=module', '-e', script, input=json.dumps(value))
            parsed = json.loads(reply.stdout)
            if failure is not None:
                assert reply.returncode != 0, 'Stale selection unexpectedly succeeded'
                assert failure in parsed.get('error', ''), parsed
            else:
                assert reply.returncode == 0, parsed
            return parsed
        empty = {'provider': '', 'model': ''}
        assert request({'action': 'current-selection'}) == empty
        selection = {'provider': 'synthetic-provider', 'model': model['id']}
        operation = {'action': 'select', **selection, 'localPorts': [18080], 'expectedSelection': empty}
        assert request(operation) == selection
        request(operation, failure='default chat model changed after review')
        assert request({'action': 'current-selection'}) == selection
        assert request({**operation, 'expectedSelection': selection}) == selection
        def protected_files():
            result = run('exec', name, 'node', '-e', """
                const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
                const dir=process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), '.pi/agent');
                console.log(JSON.stringify(['models.json','auth.json'].map(file=>fs.readFileSync(path.join(dir,file),'utf8'))));
            """)
            assert result.returncode == 0, result.stderr
            return result.stdout
        # An isolated loopback HTTP fixture exercises the installed Pi inference
        # adapter and shipped helper, without an external provider or paid call.
        server = run('exec', '-d', name, 'node', '-e', """
            const fs=require('node:fs'), http=require('node:http');
            http.createServer(async(req,res)=>{
                let body='';for await(const chunk of req)body+=chunk;
                fs.writeFileSync('/tmp/model-test-request.json',body);
                fs.appendFileSync('/tmp/model-test-requests.jsonl',body+'\\n');
                if(fs.existsSync('/tmp/model-test-reject')){
                    res.writeHead(429,{'content-type':'application/json'});
                    res.end(JSON.stringify({error:{message:'synthetic rate limit fixture-request429',type:'rate_limit'}}));return;
                }
                res.writeHead(200,{'content-type':'text/event-stream'});
                res.end('data: '+JSON.stringify({id:'synthetic-test',object:'chat.completion.chunk',
                    choices:[{index:0,delta:{role:'assistant',content:'OK'},finish_reason:'stop'}]})+'\\n\\ndata: [DONE]\\n\\n');
            }).listen(19431,'127.0.0.1',()=>fs.writeFileSync('/tmp/model-test-ready','ready'));
        """)
        assert server.returncode == 0, server.stderr
        deadline = time.monotonic() + 20
        while True:
            ready = run('exec', name, 'test', '-f', '/tmp/model-test-ready')
            if ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise AssertionError('Synthetic model HTTP fixture did not become ready')
            time.sleep(.02)
        before_test = protected_files()
        test = {'action': 'test', 'provider': 'openrouter', 'model': model['id']}
        assert request(test) == {'ok': True}
        observed = run('exec', name, 'cat', '/tmp/model-test-request.json')
        assert observed.returncode == 0, observed.stderr
        sent = json.loads(observed.stdout)
        assert sent['messages'] == [{'role': 'user', 'content': 'Reply with OK.'}], sent
        assert sent.get('max_tokens', sent.get('max_completion_tokens')) == 64, sent
        assert protected_files() == before_test, 'Testing changed provider authentication or model definitions'
        assert request({'action': 'current-selection'}) == selection, 'Testing selected a default model'
        rejected = run('exec', name, 'touch', '/tmp/model-test-reject')
        assert rejected.returncode == 0, rejected.stderr
        request(test, failure='synthetic rate limit fixture-request429')
        requests = run('exec', name, 'cat', '/tmp/model-test-requests.jsonl')
        assert requests.returncode == 0, requests.stderr
        synthetic_calls = len(requests.stdout.splitlines())
        assert protected_files() == before_test, 'Rejected test changed provider settings'
        assert request({'action': 'current-selection'}) == selection
        retained = protected_files()
        request({'action':'select', 'provider':'azure', 'model':model['id'], 'deployment':'synthetic-deployment',
                 'expectedSelection':empty}, failure='default chat model changed after review')
        request({'action':'select', 'provider':'amazon-bedrock', 'model':model['id'], 'profile_id':'synthetic-profile',
                 'expectedSelection':empty}, failure='default chat model changed after review')
        assert protected_files() == retained, 'Stale review changed provider authentication or model definitions'
        azure = {'provider': 'azure', 'model': model['id']}
        assert request({'action':'select', **azure, 'deployment':'synthetic-deployment', 'expectedSelection':selection}) == azure
        check_deployment = run('exec', name, 'node', '-e', """
            const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
            const dir=process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), '.pi/agent');
            const auth=JSON.parse(fs.readFileSync(path.join(dir,'auth.json'),'utf8'));
            if (auth.azure?.env?.AZURE_OPENAI_DEPLOYMENT_NAME_MAP !== 'synthetic-model=synthetic-deployment') process.exit(3);
        """)
        assert check_deployment.returncode == 0, 'Azure deployment selection was not stored by its actual owner'
        current = {'provider': 'amazon-bedrock', 'model': 'synthetic-profile'}
        assert request({'action':'select', 'provider':'amazon-bedrock', 'model':model['id'], 'profile_id':current['model'],
                        'expectedSelection':azure}) == current
        for malformed in (None, {}, {**selection, 'test': True}, {'provider': 7, 'model': 'synthetic-model'}):
            request({**operation, 'expectedSelection': malformed}, failure='must identify the previous provider and model')
        assert request({'action': 'current-selection'}) == current
        corrupt = """
            const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
            const dir=process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), '.pi/agent');
            fs.writeFileSync(path.join(dir, 'settings.json'), '{ synthetic corrupt settings');
        """
        broken = run('exec', name, 'node', '-e', corrupt)
        assert broken.returncode == 0, broken.stderr
        request({'action': 'current-selection'}, failure='Cannot read saved model settings')
        request({**operation, 'expectedSelection': empty}, failure='Cannot read saved model settings')
        inspected = run('exec', name, 'node', '-e', """
            const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
            const dir=process.env.PI_CODING_AGENT_DIR || path.join(os.homedir(), '.pi/agent');
            if (fs.readFileSync(path.join(dir,'settings.json'),'utf8') !== '{ synthetic corrupt settings') process.exit(3);
            const project=JSON.parse(fs.readFileSync('/workspace/.pi/settings.json','utf8'));
            if (project.defaultProvider !== 'project-provider' || project.defaultModel !== 'project-pinned') process.exit(4);
        """)
        assert inspected.returncode == 0, 'Model selection overwrote unreadable user settings'
        return {'status': 'passed', 'flows': ['real engine ownership, worker death, output after pipe closure and container FD exclusion',
                'current global default', 'permitted reviewed selection',
                'stale selection preserves current default', 'Azure/Bedrock guard precedes credential/model writes',
                'Azure deployment and Bedrock profile selections through actual owner',
                'explicit model test prompt and token limit through installed Pi', 'provider test rejection diagnostic',
                'model test preserves defaults, authentication and model definitions',
                'malformed review refused', 'corrupt user settings preserved', 'project override preserved'],
                'network': 'none', 'external_inference_calls': 0, 'synthetic_http_requests': synthetic_calls}
    finally:
        removed = run('rm', '-f', name)
        if removed.returncode:
            raise AssertionError(f'Cannot remove owned model fixture {name}: {removed.stderr}')


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == '--worker':
        engine_worker(sys.argv[2], sys.argv[3], Path(sys.argv[4]))
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('podman', 'docker'), default='podman')
    parser.add_argument('--image', required=True)
    print(json.dumps(check(**vars(parser.parse_args())), indent=2))
