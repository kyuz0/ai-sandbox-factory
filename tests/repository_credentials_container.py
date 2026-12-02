"""Exercise repository sign-in persistence in an isolated, disposable companion."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from uuid import uuid4

from ai_sandbox_factory import repositories, repository_access, sandbox


TLS_SERVICE = r'''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, ssl, sys
from pathlib import Path
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        header = self.headers.get('PRIVATE-TOKEN') or self.headers.get('Authorization')
        Path('/private/requests.jsonl').open('a').write(json.dumps({'path':self.path,'authorization':header})+'\n')
        body=json.dumps({'fixture':True,'echo':header}).encode()
        self.send_response(200)
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain('/private/fixture-cert.pem','/private/fixture-key.pem')
server.socket=context.wrap_socket(server.socket,server_side=True)
print(server.server_port,flush=True)
server.serve_forever()
'''


def check_authenticated(image, client_image):
    """Use the installed client and broker, with TLS and synthetic credentials."""
    name = 'repository-auth-' + uuid4().hex[:12]
    config = {'name':name, 'engine':'podman', 'uid':1000, 'gid':1000,
              'primary_agent':'pi', 'image_source':'local'}
    worker, _ = repository_access.names(config)
    service = None
    original_run = sandbox.run

    def trusted_fixture(command, **kwargs):
        # Trust only this test CA inside the actual broker process. Production
        # code and the workspace client keep their ordinary TLS behavior.
        if 'run' in command and '/app/repository_broker.py' in command:
            position = command.index('--entrypoint=python3')
            command = command[:position] + ['--env', 'SSL_CERT_FILE=/private/fixture-cert.pem'] + command[position:]
        return original_run(command, **kwargs)

    def engine(*args, **kwargs):
        return subprocess.run(['podman', *args], check=True, capture_output=True, text=True, **kwargs).stdout.strip()

    with tempfile.TemporaryDirectory(prefix=name) as temporary, \
            patch('ai_sandbox_factory.image_sources.runtime', return_value=image), \
            patch.object(sandbox, 'run', side_effect=trusted_fixture):
        state = Path(temporary)
        try:
            # A placeholder grant starts the normal socket mount; the selected
            # test service gets its ephemeral port before any authenticated call.
            config['repositories'] = repositories.settings([{'url':'https://localhost/example/project','mode':'read','forge':'gitlab'}])
            repository_access.up(config, state)
            cert, key = state / 'cert.pem', state / 'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256',
                            '-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=localhost',
                            '-addext','subjectAltName=IP:127.0.0.1'], check=True, capture_output=True)
            engine('exec','-i',worker,'python3','-c',
                   'import json,sys;from pathlib import Path;[(Path("/private")/name).write_text(value) for name,value in json.load(sys.stdin).items()]',
                   input=json.dumps({'fixture-cert.pem':cert.read_text(),'fixture-key.pem':key.read_text()}))
            service = subprocess.Popen(['podman','exec',worker,'python3','-u','-c',TLS_SERVICE],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            port = service.stdout.readline().strip()
            assert port.isdecimal(), 'The synthetic TLS service did not announce its listening port'
            config['repositories'] = repositories.settings([
                {'url':f'https://127.0.0.1:{port}/example/github','forge':'github','mode':'read'},
                {'url':f'https://127.0.0.1:{port}/example/gitlab','forge':'gitlab','mode':'read'}])
            repository_access.configure(config, worker)
            repository_access.write_manifest(config, state)
            root = repository_access.runtime_root(config, state)
            tokens = {}
            for row in config['repositories']:
                token = 'synthetic-' + row['forge'] + '-private-token'
                tokens[row['forge']] = token
                repository_access.deliver(config, worker, {'operation':'save-token',
                    'repository':repositories.identifier(row), 'token':token})
                request = ['run','--rm','--network=none','--userns=keep-id:uid=1000,gid=1000','--user=1000:1000',
                           '--label',sandbox.LABEL+'='+name,'--cap-drop=ALL','--security-opt=no-new-privileges',
                           '-v',str(root)+':/opt/pi-security/config:ro,z','--entrypoint=sandbox-repo',client_image,
                           '--repo',row['url']]
                response = engine(*request, 'GET', 'pulls' if row['forge']=='github' else 'merge_requests')
                assert json.loads(response)['fixture'] is True, response
                assert all(secret not in response for secret in tokens.values()), response
                denied = subprocess.run(['podman',*request,'POST','pulls' if row['forge']=='github' else 'merge_requests'],
                                        capture_output=True, text=True)
                assert denied.returncode != 0 and 'Read only' in denied.stderr, denied.stderr
            requests = [json.loads(line) for line in engine('exec',worker,'cat','/private/requests.jsonl').splitlines()]
            assert requests == [
                {'path':'/api/v3/repos/example/github/pulls','authorization':'Bearer '+tokens['github']},
                {'path':'/api/v4/projects/example%2Fgitlab/merge_requests','authorization':tokens['gitlab']}], requests
            engine('run','--rm','--network=none','--userns=keep-id:uid=1000,gid=1000','--user=1000:1000',
                   '--label',sandbox.LABEL+'='+name,
                   '-v',str(root)+':/opt/pi-security/config:ro,z','--entrypoint=python3',client_image,
                   '-I','-c','from pathlib import Path; root=Path("/opt/pi-security/config"); '
                   'assert (root/"repository-connections.json").is_file(); '
                   'assert not Path("/private/repository-tokens.json").exists(); '
                   'assert all(b"synthetic-" not in p.read_bytes() for p in root.rglob("*") if p.is_file())')
            print('PASS installed workspace helper authenticates GitHub and GitLab through the actual TLS broker; '
                  'read-only changes stay blocked and token echoes are redacted', flush=True)
        finally:
            repository_access.down(config)
            if service is not None:
                service.communicate(timeout=15)
            repository_access.delete_volume(config)
            assert not engine('ps','-aq','--filter','label='+sandbox.LABEL+'='+name)
            assert not engine('volume','ls','-q','--filter','label='+sandbox.LABEL+'='+name)
            print('PASS authenticated fixture containers and private volume removed', flush=True)


def check(image):
    name = 'repository-credentials-' + uuid4().hex[:12]
    row, = repositories.settings([{'url':'https://github.com/example/project','mode':'read'}])
    config = {'name':name,'engine':'podman','uid':1000,'gid':1000,'primary_agent':'pi',
              'repositories':[row], 'image_source':'local'}
    identifier = repositories.identifier(row)
    worker, volume = repository_access.names(config)
    def engine(*args):
        return subprocess.run(['podman',*args],check=True,capture_output=True,text=True).stdout.strip()
    with tempfile.TemporaryDirectory(prefix=name) as temporary, patch('ai_sandbox_factory.image_sources.runtime',return_value=image):
        state = Path(temporary)
        try:
            started = repository_access.up(config,state,private_only=True)
            assert started, 'The private companion did not start'
            inspect, = json.loads(engine('inspect',worker))
            assert inspect['HostConfig']['NetworkMode'] == 'none', inspect['HostConfig']['NetworkMode']
            assert not (repository_access.runtime_root(config,state)/'repositories').exists(), 'Private setup exposed a host socket directory'
            assert all(mount['Destination'] != '/socket' or mount['Type'] == 'tmpfs' for mount in inspect['Mounts'])
            assert '/socket' in inspect['HostConfig'].get('Tmpfs', {}) or any(
                mount['Destination']=='/socket' and mount['Type']=='tmpfs' for mount in inspect['Mounts'])
            assert not any(mount.get('Type')=='bind' and str(state) in mount.get('Source','') for mount in inspect['Mounts'])
            repository_access.deliver(config,worker,{'operation':'save-token','repository':identifier,'token':'synthetic-private-repository-token'})
            repository_access.down(config)
            assert sandbox.inspect(config,worker) is None
            metadata = repository_access.private_operation(config,state,{'operation':'metadata'})
            assert metadata[identifier]['url'] == row['url']
            assert 'synthetic-private-repository-token' not in json.dumps(metadata)
            assert sandbox.inspect(config,worker) is None, 'Inspecting saved tokens left a stopped sandbox running'
            repository_access.up(config,state)
            status = repository_access.deliver(config,worker,{'operation':'metadata'})
            assert status == metadata, 'Restart lost the saved token binding'
            repository_access.deliver(config,worker,{'operation':'configure','name':name,'repositories':{}})
            assert repository_access.deliver(config,worker,{'operation':'metadata'}) == metadata, 'Disconnect erased the saved token'
            repository_access.down(config)
            repository_access.private_operation(config,state,{'operation':'forget-token','repository':identifier})
            assert repository_access.private_operation(config,state,{'operation':'metadata'}) == {}
            print('PASS private setup without networking or host sockets, persisted token, stopped metadata, restart, disconnect retention and explicit forget',flush=True)
        finally:
            repository_access.down(config)
            repository_access.delete_volume(config)
            assert not engine('ps','-aq','--filter','label='+sandbox.LABEL+'='+name)
            assert not engine('volume','ls','-q','--filter','label='+sandbox.LABEL+'='+name)
            print('PASS all disposable repository containers and volumes removed',flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--image',help='The tested Factory connector image')
    source.add_argument('--candidate-index',type=Path,help='Use the exact connector digest in this tested candidate index')
    parser.add_argument('--client-image',help='Also exercise the installed repository helper in this tested workspace image')
    args = parser.parse_args()
    if args.candidate_index:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from build_factory_images import validate_index
        args.image = validate_index(args.candidate_index, ['connector'])['connector']
        subprocess.run(['podman','pull',args.image], check=True)
    check(args.image)
    if args.client_image:
        check_authenticated(args.image, args.client_image)
