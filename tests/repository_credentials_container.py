"""Exercise repository sign-in persistence in an isolated, disposable companion."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from uuid import uuid4

from ai_sandbox_factory import repositories, repository_access, sandbox
from ai_sandbox_factory.connectors import runtime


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
    parser.add_argument('--image',required=True,help='The tested Factory connector image')
    check(parser.parse_args().image)
