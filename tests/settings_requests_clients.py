"""Exercise the installed request helper through Pi tools using synthetic services."""
import argparse
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

from ai_sandbox_factory import operations, primary_agents, request_access, runtime_context, sandbox, settings_requests
from ai_sandbox_factory.containers.dev.shared import request_contract as contract

ROOT = Path(__file__).resolve().parents[1]

# This service records tool transport only. The production receiver owns request
# authentication, slot transitions and approval isolation in its separate suite.
RECEIVER = r'''
import json, os, socket
from pathlib import Path
configuration=json.loads(Path('/fixture/manifest.json').read_text())
server=socket.socket(socket.AF_UNIX)
server.bind('/socket/api.sock');os.chmod('/socket/api.sock',0o666);server.listen()
print('ready',flush=True)
while True:
    channel,_=server.accept()
    with channel,channel.makefile('rb') as stream:
        value=json.loads(stream.readline(65537))
        if value.get('token')!=configuration['token']:
            response={'ok':False,'error':'Synthetic request token rejected.'}
        else:
            with Path('/dev/shm/events.jsonl').open('a') as log:
                log.write(json.dumps({'action':value['action'],'body':value['body']})+'\n')
            response={'ok':True,'result':{'id':'a'*32,'state':'pending','marker':'FACTORY_REQUEST_RECEIVER'}}
        channel.sendall((json.dumps(response)+'\n').encode())
'''

MODEL = r'''
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
from request_result_probe import model_request_result
MARKER='FACTORY REQUEST TOOL VERIFIED'
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        declared=value.get('tools',[])
        names=[tool.get('function',tool).get('name','') for tool in declared]
        namespace=next((tool['name'] for tool in declared if tool.get('type')=='namespace' and any(inner.get('name')=='sandbox_request' for inner in tool.get('tools',[]))),None)
        name='sandbox_request' if namespace else next((name for name in names if name.endswith('sandbox_request')),None)
        action=json.loads(Path('/fixture/case.json').read_text()) if Path('/fixture/case.json').exists() else {'action':'status'}
        observed=model_request_result(value)
        with Path('/tmp/model-events.jsonl').open('a') as log:
            log.write(json.dumps({'tools':names,'namespace':namespace,'result_id':(observed or {}).get('id')})+'\n')
        def references(value):
            if isinstance(value,dict):
                if value.get('type')=='tool_reference' and value.get('tool_name','').endswith('sandbox_request'):
                    yield value['tool_name']
                for child in value.values(): yield from references(child)
            elif isinstance(value,list):
                for child in value: yield from references(child)
        name=name or next(references(value.get('messages',[])),None)
        has_result=bool(observed) if Path('/fixture/production-receiver').exists() else 'FACTORY_REQUEST_RECEIVER' in json.dumps(value)
        text=MARKER if has_result else 'FACTORY REQUEST TOOL FAILED missing sandbox_request'
        events=[]
        if self.path.split('?',1)[0].endswith('/responses'):
            if name and not has_result:
                item={'id':'fc_fixture','call_id':'request-fixture','type':'function_call','name':name,
                      'arguments':json.dumps(action),'status':'completed'}
                if namespace: item['namespace']=namespace
            else:
                item={'id':'msg_fixture','type':'message','role':'assistant','status':'completed',
                      'content':[{'type':'output_text','text':text,'annotations':[]}]}
            response={'id':'resp_fixture','status':'completed','output':[item],
                      'usage':{'input_tokens':10,'output_tokens':3,'total_tokens':13}}
            events=[(None,{'type':'response.created','response':{**response,'status':'in_progress','output':[]}}),
                    (None,{'type':'response.output_item.added','output_index':0,'item':{**item,'status':'in_progress'}}),
                    (None,{'type':'response.output_item.done','output_index':0,'item':item}),
                    (None,{'type':'response.completed','response':response})]
        elif self.path.split('?',1)[0].endswith('/messages'):
            block={'type':'tool_use','id':'request-fixture','name':name,'input':action} if name and not has_result else {'type':'text','text':text}
            searched='fixture-tool-search' in json.dumps(value.get('messages',[]))
            if not name and 'ToolSearch' in names and not searched:
                block={'type':'tool_use','id':'fixture-tool-search','name':'ToolSearch','input':{'query':'select:mcp__factory_workspace__sandbox_request'}}
            message={'id':'msg_fixture','type':'message','role':'assistant','model':value['model'],
                     'content':[],'stop_reason':None,'usage':{'input_tokens':10,'output_tokens':0}}
            if block['type']=='tool_use':
                initial={**block,'input':{}}
                delta={'type':'input_json_delta','partial_json':json.dumps(block['input'])}
            else:
                initial={**block,'text':''}
                delta={'type':'text_delta','text':block['text']}
            events=[('message_start',{'type':'message_start','message':message}),
                    ('content_block_start',{'type':'content_block_start','index':0,'content_block':initial}),
                    ('content_block_delta',{'type':'content_block_delta','index':0,'delta':delta}),
                    ('content_block_stop',{'type':'content_block_stop','index':0}),
                    ('message_delta',{'type':'message_delta','delta':{'stop_reason':'tool_use' if block['type']=='tool_use' else 'end_turn'},'usage':{'output_tokens':3}}),
                    ('message_stop',{'type':'message_stop'})]
        else:
            delta={'tool_calls':[{'index':0,'id':'request-fixture','type':'function','function':{'name':name,'arguments':json.dumps(action)}}]} if name and not has_result else {'content':text}
            events=[(None,{'id':'fixture','model':'fixture','object':'chat.completion.chunk','created':1,
                          'choices':[{'index':0,'delta':{'role':'assistant',**delta},'finish_reason':None}]}),
                    (None,{'id':'fixture','model':'fixture','object':'chat.completion.chunk','created':1,
                          'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls' if 'tool_calls' in delta else 'stop'}]})]
        payload=''.join((('event: '+kind+'\n') if kind else '')+'data: '+json.dumps(data)+'\n\n' for kind,data in events)
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(payload.encode())));self.end_headers();self.wfile.write(payload.encode())
server=ThreadingHTTPServer(('127.0.0.1',19381),Handler)
print('ready',flush=True);server.serve_forever()
'''


NATIVE_DRIVER = r'''
import json,os,subprocess,sys
from pathlib import Path
sys.path.insert(0,'/opt/primary')
agent=sys.argv[1]
settings=json.loads(Path('/run/primary-runtime/settings.json').read_text())
home=Path('/home/node') / ('.codex' if agent=='codex' else '.claude')
home.mkdir(exist_ok=True)
env=dict(os.environ)
if agent=='codex':
    from codex_client import configure
    import tomlkit
    configure(home,settings)
    path=home/'config.toml'
    config=tomlkit.parse(path.read_text())
    config['model']='fixture-model';config['model_provider']='fixture'
    config['model_providers']={'fixture':{'name':'Fixture','base_url':'http://127.0.0.1:19381/v1',
        'env_key':'FIXTURE_API_KEY','wire_api':'responses','requires_openai_auth':False}}
    path.write_text(tomlkit.dumps(config))
    env.update(CODEX_HOME=str(home),FIXTURE_API_KEY='synthetic')
    command=['/usr/local/bin/factory-agent','exec','--skip-git-repo-check','--json','Factory settings request fixture']
else:
    from claude_client import configure
    configure(home,settings)
    env.update(CLAUDE_CONFIG_DIR=str(home),ANTHROPIC_API_KEY='synthetic',ANTHROPIC_BASE_URL='http://127.0.0.1:19381',
        DISABLE_TELEMETRY='1',DISABLE_ERROR_REPORTING='1',DISABLE_AUTOUPDATER='1',CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
    command=['/usr/local/bin/factory-agent','--print','--verbose','--output-format','stream-json',
        '--model','claude-haiku-4-5-20251001','--no-chrome','Factory settings request fixture']
result=subprocess.run(command,env=env,cwd='/workspace',text=True,capture_output=True,timeout=180)
print(result.stdout,flush=True)
print(result.stderr,file=sys.stderr,flush=True)
if result.returncode: raise SystemExit(result.returncode)
if 'FACTORY REQUEST TOOL VERIFIED' not in result.stdout: raise RuntimeError('Native model did not receive the request-tool result.')
'''


def engine(*args, check=True, **kwargs):
    result = subprocess.run(['podman', *map(str, args)], text=True, capture_output=True, **kwargs)
    if check and result.returncode:
        raise RuntimeError(f'Container fixture {args[0]} exited {result.returncode}: {result.stdout}\n{result.stderr}')
    return result


def check(image, receiver_image, agent="pi", output=None, *, installed=False, receiver_id=None, model_image=None):
    name = 'factory-request-client-' + secrets.token_hex(6)
    receiver, volume = name + '-receiver', name + '-socket'
    model_proxy=name+'-model'
    base = ['--pull=never','--network=none','--http-proxy=false','--userns=keep-id:uid=1000,gid=1000',
            '--cap-drop=ALL','--security-opt=no-new-privileges']
    with tempfile.TemporaryDirectory(prefix=name) as temporary:
        root = Path(temporary)
        stage = root / 'fixture'
        stage.mkdir()
        tools = stage / 'cli-tools'
        shutil.copytree(ROOT / 'ai_sandbox_factory/containers/dev/cli-tools', tools)
        for filename in ('request_contract.py', 'network_rules.py', 'debian_packages.py', 'gpu_devices.py'):
            shutil.copyfile(ROOT / 'ai_sandbox_factory/containers/dev/shared' / filename, tools / filename)
        for filename, source in [('request-tool.mjs','security/request-tool.mjs'), ('bootstrap.py','bootstrap.py')]:
            shutil.copyfile(ROOT / 'ai_sandbox_factory/containers/dev' / source, stage / filename)
        (stage / 'receiver.py').write_text(RECEIVER)
        (stage / 'model.py').write_text(MODEL)
        shutil.copytree(ROOT / 'ai_sandbox_factory/containers/primary', stage / 'primary')
        (stage / 'native-driver.py').write_text(NATIVE_DRIVER)
        shutil.copyfile(ROOT / 'tests/settings_requests_agy.py', stage / 'settings_requests_agy.py')
        shutil.copyfile(ROOT / 'tests/request_result_probe.py', stage / 'request_result_probe.py')
        shutil.copyfile(ROOT / 'ai_sandbox_factory/containers/primary-worker/sandbox-update.py', stage / 'sandbox-update.py')
        case = ({'action': 'submit', 'request': {'version': 2, 'changes': [{'type': 'set_web_search_enabled', 'enabled': True}], 'reason': 'Synthetic request transport fixture.'}}
                if agent == 'codex' else {'action': 'cancel', 'id': 'a' * 32} if agent == 'claude' else {'action': 'schema'} if agent == 'agy' else {'action': 'status'})
        if installed:
            case={'action':'submit','request':{'version':2,'changes':[
                {'type':'add_destinations','destinations':[{'host':'docs.example.test','port':443}]},
                {'type':'set_web_search_enabled','enabled':True},
                {'type':'install_system_packages','packages':['hello']}],
                'reason':'The synthetic task needs documentation, search and the hello program.'}}
            (stage/'production-receiver').touch()
        (stage / 'case.json').write_text(json.dumps(case))
        manifest = {'version':1, 'token':secrets.token_urlsafe(32)}
        (stage / 'manifest.json').write_text(json.dumps(manifest))
        state = root / name
        state.mkdir()
        (state / 'project').mkdir()
        config = {'name':name,'engine':'podman','uid':1000,'gid':1000,'network':'allowlist',
                  'options':{'browser':False,'compaction_recall':'off'},'workspace':str(state / 'project'),
                  'common':sandbox.common_profile(),'primary_agent':agent}
        if installed:
            config['image_source']='prebuilt'
        sandbox.write_json(state/'config.json',config)
        runtime = state / ('runtime-config' if agent == 'pi' else 'primary-runtime')
        runtime.mkdir()
        if not installed:
            (runtime / 'settings-request.json').write_text(json.dumps(manifest))
        try:
            if installed:
                request_mounts=request_access.prepare(config,state,None,image)
                assert request_mounts,(state/'settings-requests/availability.json').read_text()
                actual_receiver=request_access._owned(config,state.parent)
                assert actual_receiver and actual_receiver['Image'].removeprefix('sha256:')==receiver_id.removeprefix('sha256:'),actual_receiver
            else:
                engine('volume','create','--label',sandbox.LABEL+'='+name,volume)
                engine('run','--rm',*base,'--cap-add=CHOWN','--user=0:0','-v',volume+':/socket:rw,z',
                       '--entrypoint=python3',receiver_image,'-c',"import os;os.chmod('/socket',0o755);os.chown('/socket',1000,1000)")
                engine('run','-d',*base,'--user=1000:1000','--name',receiver,'--label',sandbox.LABEL+'='+name,
                       '--read-only','-v',volume+':/socket:rw,z','-v',str(stage)+':/fixture:ro,z',
                       '--entrypoint=python3',receiver_image,'-u','/fixture/receiver.py')
                request_mounts=['-v',volume+':/run/settings-requests:ro,z']
            if agent == 'pi':
                sandbox.prepare_options(config, state)
            else:
                primary_agents.prepare_workspace(config, state)
                primary_agents.write_context(config, state)
            runtime_context.publish_saved(state)
            mounts = [(stage,'/fixture','ro,z'),
                      (runtime,'/opt/pi-security/config' if agent == 'pi' else '/run/primary-runtime','ro,z')]
            if installed:
                if agent=='pi': mounts += [(state/'options.json','/opt/sandbox/options.json','ro,z')]
            elif agent == 'pi':
                mounts += [(tools,'/opt/cli-tools','ro,z')]
                mounts += [(stage/'request-tool.mjs','/opt/pi-security/request-tool.mjs','ro,z'),
                           (stage/'bootstrap.py','/usr/local/lib/sandbox-bootstrap.py','ro,z'),
                           (state/'options.json','/opt/sandbox/options.json','ro,z')]
            else:
                mounts += [(tools,'/opt/cli-tools','ro,z'),(stage/'primary','/opt/primary','ro,z'),(stage/'sandbox-update.py','/opt/sandbox/sandbox-update.py','ro,z')]
            args=['run','-d',*base,'--user=1000:1000','--name',name,'--label',sandbox.LABEL+'='+name,
                  '--tmpfs','/workspace:rw,mode=1777','--tmpfs','/run/primary-workspace:rw,mode=1777',*request_mounts]
            for source,target,mode in mounts:
                args += ['-v',f'{source}:{target}:{mode}']
            engine(*args,'--entrypoint=sleep',image,'infinity')
            if installed:
                actual=json.loads(engine('inspect',name).stdout)[0]
                assert not {'/opt/cli-tools','/opt/primary','/usr/local/lib/sandbox-bootstrap.py'} & {row['Destination'] for row in actual['Mounts']},actual['Mounts']
            if agent == 'pi':
                engine('exec',name,'python3','/usr/local/lib/sandbox-bootstrap.py')
            else:
                engine('exec','-d',name,'sh','-c',f'bash /opt/primary/worker.sh {agent} > /tmp/request-tools.log 2>&1')
                deadline=time.monotonic()+30
                while engine('exec',name,'test','-S','/run/primary-workspace/tools.sock',check=False).returncode:
                    diagnostic=engine('exec',name,'cat','/tmp/request-tools.log',check=False).stdout
                    if diagnostic.strip() or time.monotonic()>deadline:
                        raise RuntimeError('Workspace request-tool service did not become ready: '+diagnostic)
                    time.sleep(.05)
                messages=[{'jsonrpc':'2.0','id':1,'method':'tools/list'},
                          {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'browser','arguments':{'code':'1'}}}]
                discovery=engine('exec','-i',name,'socat','STDIO','UNIX-CONNECT:/run/primary-workspace/tools.sock',
                              input=''.join(json.dumps(message)+'\n' for message in messages))
                replies={row['id']:row for row in map(json.loads,discovery.stdout.splitlines())}
                assert [tool['name'] for tool in replies[1]['result']['tools']]==['sandbox_request'],replies
                assert replies[2]['result']['isError'],replies
            catalogue={'providers':{'fixture':{'api':'openai-completions','baseUrl':'http://127.0.0.1:19381/v1',
                'apiKey':'synthetic-fixture-only','models':[{'id':'fixture','name':'Fixture','reasoning':False,
                'input':['text'],'contextWindow':131072,'maxTokens':2048,
                'cost':dict.fromkeys(('input','output','cacheRead','cacheWrite'),0)}]}}}
            if agent == 'pi':
                engine('exec','-i',name,'tee','/home/node/.pi/agent/models.json',input=json.dumps(catalogue))
            engine('exec','-d',name,'sh','-c','python3 -u /fixture/model.py > /tmp/fixture-model.log 2>&1')
            deadline=time.monotonic()+30
            while 'ready' not in engine('exec',name,'cat','/tmp/fixture-model.log',check=False).stdout:
                if time.monotonic()>deadline:
                    raise RuntimeError('Synthetic model did not start: '+engine('exec',name,'cat','/tmp/fixture-model.log',check=False).stdout)
                time.sleep(.05)
            if agent == 'pi':
                result=engine('exec','-w','/workspace',name,'pi','--print','--no-session','--provider','fixture',
                              '--model','fixture','Factory settings request fixture')
            elif agent == 'agy':
                if installed:
                    # TLS interception belongs only to the synthetic service,
                    # not to the production workspace being exercised.
                    assert model_image,'The installed Antigravity fixture needs its verified controller image for the synthetic model proxy.'
                    shared=stage/'model-runtime'
                    shared.mkdir()
                    engine('run','-d','--pull=never','--network=container:'+name,'--http-proxy=false',
                           '--userns=container:'+name,'--user=1000:1000','--cap-drop=ALL',
                           '--security-opt=no-new-privileges','--name',model_proxy,'--label',sandbox.LABEL+'='+name,
                           '-v',str(stage)+':/fixture:ro,z','-v',str(shared)+':/fixture-model:rw,z',
                           '--env','PYTHONPATH=/fixture','--env','FACTORY_REQUEST_MODEL_FIXTURE=/fixture-model',
                           '--entrypoint','/bin/sh',model_image,'-c',
                           'exec /opt/agy-proxy/bin/mitmdump --listen-host 127.0.0.1 --listen-port 19382 '
                           '--set confdir=/fixture-model/cert --set connection_strategy=lazy --set upstream_cert=false '
                           '-s /fixture/settings_requests_agy.py > /fixture-model/proxy.log 2>&1')
                    deadline=time.monotonic()+30
                    while not (shared/'cert/mitmproxy-ca-cert.pem').exists():
                        running=json.loads(engine('inspect',model_proxy).stdout)[0]['State']['Running']
                        if not running or time.monotonic()>deadline:
                            diagnostic=(shared/'proxy.log').read_text() if (shared/'proxy.log').exists() else 'No proxy log was created.'
                            raise RuntimeError('Synthetic Antigravity model proxy did not start: '+diagnostic)
                        time.sleep(.05)
                    # Only synthetic service data is shared. Product tools and
                    # dependencies remain those installed in the workspace.
                    result=engine('exec','-w','/workspace','--env','FACTORY_REQUEST_EXTERNAL_PROXY=/fixture/model-runtime',
                                  name,'python3','/fixture/settings_requests_agy.py')
                else:
                    result=engine('exec','-w','/workspace',name,'/opt/agy-proxy/bin/python','/fixture/settings_requests_agy.py')
            else:
                result=engine('exec','-w','/workspace',name,'python3','/fixture/native-driver.py',agent)
            if 'FACTORY REQUEST TOOL VERIFIED' not in result.stdout:
                raise AssertionError(f'{agent} fixture did not observe the request result: '+result.stdout+'\n'+result.stderr)
            if agent=='agy' and output is not None:
                output.mkdir(parents=True,exist_ok=True)
                (output/'agy-model-events.jsonl').write_text(engine('exec',name,'cat','/tmp/model-events.jsonl').stdout)
            if installed:
                manager=settings_requests.Requests(operations.Service(root))
                current=manager.show(name)
                assert current['state']=='pending' and current['request']==contract.validate(case['request']),current
                from request_result_probe import verify_receipts
                observed=verify_receipts([json.loads(line) for line in engine('exec',name,'cat','/tmp/model-events.jsonl').stdout.splitlines()],current['id'])
                manager.reject(name,current['id'])
                result=json.loads(engine('exec',name,'sandbox-request','status').stdout)
                assert result['state']=='rejected' and result['id']==current['id'],result
                if output is not None:
                    output.mkdir(parents=True,exist_ok=True)
                    (output/(agent+'-result.json')).write_text(json.dumps({'agent':agent,'image':image,
                        'changes':current['request']['changes'],'model_request_ids':observed,'host_request_id':current['id'],'host_result':result['state']})+'\n')
                print(f'PASS assembled {agent}: shipped tools submit three grouped changes to the production receiver; native model observes its receipt and host rejection is queryable with Browser off.',flush=True)
            else:
                events=[json.loads(line) for line in engine('exec',receiver,'cat','/dev/shm/events.jsonl').stdout.splitlines()]
                body = case['request'] if case['action'] == 'submit' else {'id':case['id']} if 'id' in case else {}
                assert events==[{'action':case['action'],'body':body}],events
                print(f'PASS installed {agent} tool invokes the fixed helper and receives the synthetic receiver result with browser off.',flush=True)
        except Exception as error:
            if installed:
                try:
                    host_status=settings_requests.Requests(operations.Service(root)).show(config['name'])
                except (OSError,ValueError) as status_error:
                    host_status={'diagnostic':str(status_error)}
                print('Host request state before fixture cleanup: '+json.dumps(host_status),flush=True)
                if output is not None:
                    output.mkdir(parents=True,exist_ok=True)
                    (output/(agent+'-host-state.json')).write_text(json.dumps(host_status,indent=2)+'\n')
            if output is not None:
                output.mkdir(parents=True,exist_ok=True)
                (output/(agent+'-failure.txt')).write_text(str(error))
            for container,path in ((name,'/tmp/model-events.jsonl'),(name,'/tmp/fixture-model.log')):
                diagnostic=engine('exec',container,'cat',path,check=False).stdout
                if output is not None:
                    output.mkdir(parents=True,exist_ok=True)
                    (output/(agent+'-'+Path(path).name)).write_text(diagnostic)
                print(diagnostic,flush=True)
            raise
        finally:
            # Namespace consumers must exit before their owning workspace.
            engine('rm','-f','--ignore',model_proxy)
            engine('rm','-f','--ignore',name,receiver)
            if installed:
                request_access.forget(config,state)
            else:
                engine('volume','rm',volume,check=False)
            assert not engine('ps','-aq','--filter','label='+sandbox.LABEL+'='+name).stdout.strip()
            assert not engine('volume','ls','-q','--filter','label='+sandbox.LABEL+'='+name).stdout.strip()
            print('PASS owned client fixture containers and volume removed.',flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pi-image')
    parser.add_argument('--native-image',action='append',default=[],metavar='AGENT=IMAGE')
    parser.add_argument('--receiver-image',required=True)
    parser.add_argument('--output',type=Path,help='Keep synthetic failure diagnostics outside the checkout')
    args=parser.parse_args()
    if not args.pi_image and not args.native_image:
        parser.error('Provide --pi-image or --native-image AGENT=IMAGE.')
    if args.pi_image:
        check(args.pi_image,args.receiver_image,output=args.output)
    for entry in args.native_image:
        agent,image=entry.split('=',1)
        if agent not in ('codex','claude','agy'):
            parser.error('Choose codex, claude or agy for the native fixture.')
        check(image,args.receiver_image,agent,output=args.output)
