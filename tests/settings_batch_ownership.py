"""Verify lifecycle/job ownership through a real container-engine client."""
import argparse
import fcntl
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_sandbox_factory import operation_locks, sandbox, settings_jobs, system_packages


def worker(root):
    config = json.loads((root / 'config.json').read_text())
    operation_locks.private_runtime_dir = lambda: root / 'locks'
    with operation_locks.sandbox(config['name'], 'install packages in'):
        with (root / 'job.lock').open('a+') as job:
            fcntl.flock(job, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inherited = operation_locks.factory_child(config['name'])['pass_fds']
            # Exercise the actual installer/engine command path without a
            # package download. The host controls the workload's completion.
            system_packages.INSTALL = ('set -eu; touch /fixture/entered; '
                'while [ ! -e /fixture/release ]; do sleep 0.05; done')
            system_packages.install(config, ['hello'], None, state=root, pass_fds=(*inherited, job.fileno()))


def check(image):
    name = 'batch-ownership-' + secrets.token_hex(6)
    config = {'name':name, 'engine':'podman', 'network':'unrestricted'}
    container = sandbox.names(config)[0]
    with tempfile.TemporaryDirectory(prefix='factory-batch-ownership-') as directory:
        root = Path(directory)
        (root / 'locks').mkdir(mode=0o700)
        (root / 'config.json').write_text(json.dumps(config))
        process = None
        def engine(*args):
            return subprocess.run(['podman',*args],check=True,capture_output=True,text=True)
        def wait_for(predicate, message):
            deadline = time.monotonic() + 60
            while not predicate():
                if process and process.poll() is not None and not (root / 'entered').exists():
                    raise AssertionError(f'{message}; worker exited {process.returncode}: '
                                         + (root / 'worker.log').read_text())
                if time.monotonic() >= deadline:
                    raise AssertionError(message + '\n' + (root / 'worker.log').read_text())
                time.sleep(.02)
        try:
            engine('run','-d','--pull=never','--network=none','--http-proxy=false',
                   '--cap-drop=ALL','--security-opt=no-new-privileges',
                   '--label',sandbox.LABEL+'='+name,'--name',container,
                   '-v',str(root)+':/fixture:rw,z','--entrypoint','/bin/sleep',image,'infinity')
            with (root / 'worker.log').open('w') as log:
                process = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',str(root)],
                    cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
                wait_for(lambda:(root / 'entered').exists(),'The real engine client did not start its controlled workload.')
                process.kill()
                process.wait()
                assert process.returncode == -9,process.returncode
                with patch.object(operation_locks,'private_runtime_dir',return_value=root/'locks'):
                    assert operation_locks.in_use(name),'The engine client lost lifecycle ownership after worker death.'
                    try:
                        with operation_locks.sandbox(name,'replace'):
                            raise AssertionError('Another operation acquired lifecycle ownership while the engine client was working.')
                    except operation_locks.LockBusy:
                        pass
                    assert settings_jobs.locked(root/'job.lock'),'The engine client lost job ownership after worker death.'
                    (root/'release').touch()
                    wait_for(lambda:not operation_locks.in_use(name) and not settings_jobs.locked(root/'job.lock'),
                             'The completed engine client did not release lifecycle and job ownership.')
                assert json.loads(engine('inspect',container).stdout)[0]['State']['Running']
                print('PASS real engine client retains lifecycle and job ownership after worker death, then releases both on completion.',flush=True)
        finally:
            (root/'release').touch()
            if process and process.poll() is None:
                process.kill()
                process.wait()
            subprocess.run(['podman','rm','-f','--ignore',container],check=True,capture_output=True)
            assert not engine('ps','-aq','--filter','label='+sandbox.LABEL+'='+name).stdout.strip()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image')
    parser.add_argument('--worker',type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
    elif args.image:
        check(args.image)
    else:
        parser.error('Provide --image for the already available test image.')
