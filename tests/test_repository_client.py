"""Exercise the shipped helper with real Git and a synthetic HTTPS Git server."""
import json
from contextlib import nullcontext, redirect_stderr
import io
from email.message import Message
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
import unittest
from urllib.parse import urlsplit

from repository_fixture import Companion, Provider, TOOLS, certificate, broker, module

client = module('repository_client', TOOLS / 'repository_client.py')


class RepositoryGitClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_directory = tempfile.TemporaryDirectory()
        cls.cert, cls.key = certificate(Path(cls.cert_directory.name))

    @classmethod
    def tearDownClass(cls):
        cls.cert_directory.cleanup()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.provider = Provider(self.cert, self.key)
        self.addCleanup(self.provider.close)
        self.repo = {'url': self.provider.url + '/team/project', 'forge': 'gitlab', 'mode': 'contribute',
                     'branch_prefix': 'ai-', 'issues': False}
        self.companion = Companion(self.root, self.cert, [self.repo])
        self.addCleanup(self.companion.close)
        self.companion.token(self.repo)
        server = self.root / 'server/team/project.git'
        server.parent.mkdir(parents=True)
        self.command('git', 'init', '--bare', str(server))
        self.command('git', '--git-dir', str(server), 'config', 'http.receivepack', 'true')
        self.backend = Path(self.command('git', '--exec-path').stdout.strip()) / 'git-http-backend'
        for method, path in [('GET', '/info/refs?service=git-upload-pack'),
                             ('GET', '/info/refs?service=git-receive-pack'),
                             ('POST', '/git-upload-pack'), ('POST', '/git-receive-pack')]:
            self.provider.responses[(method, '/team/project.git' + path)] = self.git_backend
        manifest = self.root / 'connections.json'
        manifest.write_text(json.dumps({'version': 1, 'socket': str(self.companion.socket),
                                        'repositories': self.companion.repositories}))
        self.helper = self.root / 'bin/git-remote-factory'
        self.helper.parent.mkdir()
        self.helper.write_text('#!' + sys.executable + ' -I\nimport sys\nsys.path.insert(0, ' + repr(str(TOOLS)) + ')\n'
                               'from repository_client import main\n'
                               'raise SystemExit(main(["git", *sys.argv[1:]], config_path=' + repr(str(manifest)) + '))\n')
        self.helper.chmod(0o755)
        self.environment = {**os.environ, 'PATH': str(self.helper.parent) + ':' + os.environ['PATH'],
                            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                            'GIT_AUTHOR_NAME': 'Synthetic Author', 'GIT_AUTHOR_EMAIL': 'author@example.invalid',
                            'GIT_COMMITTER_NAME': 'Synthetic Author', 'GIT_COMMITTER_EMAIL': 'author@example.invalid',
                            'https_proxy': 'http://127.0.0.1:1', 'http_proxy': 'http://127.0.0.1:1',
                            'ALL_PROXY': 'http://127.0.0.1:1', 'no_proxy': '', 'NO_PROXY': ''}

    def command(self, *args, cwd=None, check=True):
        return subprocess.run(args, cwd=cwd, env=getattr(self, 'environment', None), capture_output=True,
                              text=True, check=check, timeout=60)

    def git_backend(self, handler, request):
        path = urlsplit(request['path'])
        env = {**os.environ, 'GIT_PROJECT_ROOT': str(self.root / 'server'), 'GIT_HTTP_EXPORT_ALL': '1',
               'PATH_INFO': path.path, 'QUERY_STRING': path.query, 'REQUEST_METHOD': request['method'],
               'CONTENT_TYPE': request['headers'].get('Content-Type', ''),
               'CONTENT_LENGTH': str(len(request['body'])), 'REMOTE_USER': 'synthetic'}
        if value := request['headers'].get('Git-Protocol'):
            env['HTTP_GIT_PROTOCOL'] = value
        process = subprocess.run([str(self.backend)], input=request['body'], env=env, capture_output=True, timeout=60)
        self.assertEqual(process.returncode, 0, process.stderr)
        headers, body = process.stdout.split(b'\r\n\r\n', 1)
        fields = dict(line.decode().split(': ', 1) for line in headers.split(b'\r\n'))
        status = int(fields.pop('Status', '200').split()[0])
        return status, fields, body

    def clone(self):
        working = self.root / 'working'
        result = self.command('git', '-c', 'protocol.factory.allow=always', 'clone',
                              'factory::' + self.repo['url'] + '.git', str(working), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return working

    def test_clone_commit_push_fetch_and_api_preserve_server_decisions(self):
        working = self.clone()
        self.command('git', 'checkout', '-b', 'ai-example', cwd=working)
        (working / 'example.txt').write_text('Synthetic repository content\n')
        self.command('git', 'add', '.', cwd=working)
        self.command('git', 'commit', '-m', 'Add example', cwd=working)
        self.command('git', 'push', '-u', 'origin', 'ai-example', cwd=working)
        self.command('git', 'fetch', 'origin', cwd=working)
        self.assertEqual(self.command('git', '--git-dir', str(self.root / 'server/team/project.git'),
                                      'show', 'ai-example:example.txt').stdout, 'Synthetic repository content\n')
        # Prefix is guidance: valid remote names are left to the host's rules.
        self.command('git', 'push', 'origin', 'HEAD:other-topic', cwd=working)
        for request in self.provider.events:
            self.assertIn('Authorization', request['headers'])
        self.assertNotIn('synthetic-private-token', self.command('git', 'config', '--list', cwd=working).stdout)

    def test_read_only_allows_clone_and_local_commits_but_not_remote_push(self):
        working = self.clone()
        self.command('git', 'checkout', '-b', 'ai-example', cwd=working)
        self.command('git', 'commit', '--allow-empty', '-m', 'Local work', cwd=working)
        self.companion.server.control({'operation': 'configure', 'name': 'fixture', 'repositories':
                                      {key: {**row, 'mode': 'read'} for key, row in self.companion.repositories.items()}})
        before = len(self.provider.events)
        result = self.command('git', 'push', 'origin', 'ai-example', cwd=working, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Read only', result.stderr)
        self.assertEqual(len(self.provider.events), before)

    def test_git_host_rejects_protected_branch_and_tag_pushes(self):
        server = self.root / 'server/team/project.git'
        hook = server / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nwhile read old new ref; do\n'
                        'case "$ref" in refs/heads/main|refs/tags/*) echo "Synthetic protected reference: $ref" >&2; exit 1;; esac\n'
                        'done\n')
        hook.chmod(0o755)
        working = self.clone()
        self.command('git', 'checkout', '-b', 'ai-example', cwd=working)
        self.command('git', 'commit', '--allow-empty', '-m', 'Local work', cwd=working)
        self.command('git', 'push', 'origin', 'ai-example', cwd=working)
        for target in ('HEAD:main', 'HEAD:refs/tags/test-release'):
            result = self.command('git', 'push', 'origin', target, cwd=working, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Synthetic protected reference', result.stderr)

    def test_chunked_pack_upload_preserves_content(self):
        working = self.clone()
        self.command('git', 'checkout', '-b', 'ai-large', cwd=working)
        data = os.urandom(1024 * 1024)
        (working / 'pack.bin').write_bytes(data)
        self.command('git', 'add', 'pack.bin', cwd=working)
        self.command('git', 'commit', '-m', 'Exercise pack upload', cwd=working)
        self.command('git', '-c', 'http.postBuffer=1', 'push', 'origin', 'ai-large', cwd=working)
        result = subprocess.run(['git', '--git-dir', str(self.root / 'server/team/project.git'),
                                 'show', 'ai-large:pack.bin'], capture_output=True, check=True, timeout=60)
        self.assertEqual(result.stdout, data)
        requests = [request for request in self.provider.events if request['method'] == 'POST']
        self.assertTrue(any(request['headers'].get('Transfer-Encoding') == 'chunked' for request in requests))

    def assert_helper_cancellation(self, *, streaming=False):
        entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
        received, finished = threading.Event(), threading.Event()
        def stalled(handler, request):
            if streaming:
                handler.send_response(200)
                handler.send_header('Content-Type', 'application/x-git-upload-pack-advertisement')
                handler.send_header('Content-Length', '4096')
                handler.send_header('Connection', 'close')
                handler.end_headers()
                handler.wfile.flush()
            entered.set()
            release.wait()
            return None
        self.provider.responses[('GET','/team/project.git/info/refs?service=git-upload-pack')] = stalled
        original = broker.Tracker.cancel
        original_close, original_response = broker.Tracker.close, broker.Connection.getresponse
        def cancellation(tracker):
            result = original(tracker)
            cancelled.set()
            return result
        def response(connection):
            value = original_response(connection)
            self.assertIsNone(connection.sock)
            received.set()
            return value
        def closed(tracker):
            original_close(tracker)
            finished.set()
        process = subprocess.Popen([str(self.helper), 'origin', 'factory::' + self.repo['url']], env=self.environment,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            with patch.object(broker.Tracker, 'cancel', cancellation), patch.object(broker.Tracker,'close',closed), \
                    patch.object(broker.Connection,'getresponse',response):
                process.stdin.write('capabilities\nlist\n')
                process.stdin.flush()
                self.assertTrue(entered.wait(10), 'The actual helper did not reach the synthetic Git service')
                if streaming:
                    self.assertTrue(received.wait(10), 'The broker did not begin its detached response body')
                process.terminate()
                output, errors = process.communicate(timeout=15)
                self.assertNotEqual(process.returncode, 0)
                self.assertTrue(cancelled.wait(10), 'Terminating the helper left its Git-host request active')
                self.assertTrue(finished.wait(10), 'Terminating the helper did not finish its broker request')
                self.assertNotIn('synthetic-private-token', output + errors)
        finally:
            release.set()
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_helper_termination_cancels_its_active_upstream_request(self):
        self.assert_helper_cancellation()

    def test_helper_termination_cancels_a_stalled_response_body(self):
        self.assert_helper_cancellation(streaming=True)

    def test_connection_cancel_closes_a_stream_after_httpconnection_releases_it(self):
        entered, release, received, finished = [threading.Event() for _ in range(4)]
        def streaming(handler, request):
            handler.send_response(200)
            handler.send_header('Content-Length','4096')
            handler.send_header('Connection','close')
            handler.end_headers()
            handler.wfile.flush()
            entered.set()
            release.wait()
            return None
        self.provider.responses[('GET','/api/v4/projects/team%2Fproject')] = streaming
        connection = client.Connection(str(self.companion.socket))
        errors = []
        def read():
            try:
                connection.request('GET','/api/'+next(iter(self.companion.repositories))+'/')
                with connection.getresponse() as response:
                    received.set()
                    response.read()
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()
                finished.set()
        worker = threading.Thread(target=read,daemon=True)
        worker.start()
        try:
            self.assertTrue(entered.wait(10))
            self.assertTrue(received.wait(10))
            self.assertIsNone(connection.sock)
            connection.cancel()
            self.assertTrue(finished.wait(10),'The response stream survived cancellation')
            self.assertTrue(errors)
        finally:
            connection.cancel()
            release.set()
            worker.join(10)

    def test_disconnected_relay_client_does_not_raise_while_sending_error_headers(self):
        remote = Mock()
        remote.connect.side_effect = OSError('Synthetic missing companion')
        relay = object.__new__(client.Relay)
        relay.server = SimpleNamespace(config={'socket':'/synthetic/api.sock'},active=set(),active_lock=threading.Lock())
        relay.send_response = Mock()
        relay.send_header = Mock()
        relay.end_headers = Mock(side_effect=BrokenPipeError('Synthetic departed caller'))
        relay.wfile = Mock()
        with patch.object(client,'Connection',return_value=remote), redirect_stderr(io.StringIO()):
            relay.handle_request()
        relay.end_headers.assert_called_once()
        remote.close.assert_called_once()
        self.assertEqual(relay.server.active,set())

    def test_relay_no_body_statuses_do_not_add_chunked_framing(self):
        for status in (204,304):
            with self.subTest(status=status):
                remote = MagicMock()
                response = remote.getresponse.return_value.__enter__.return_value
                response.status = status
                response.getheader.return_value = None
                relay = object.__new__(client.Relay)
                relay.server = SimpleNamespace(config={'socket':'/fixture/api.sock'}, repository_id='fixture',
                                               active=set(),active_lock=threading.Lock())
                relay.headers, relay.rfile, relay.wfile = Message(), io.BytesIO(), io.BytesIO()
                relay.path, relay.command, relay.connection = '/info/refs?service=git-upload-pack', 'GET', Mock()
                relay.send_response, relay.send_header, relay.end_headers = Mock(), Mock(), Mock()
                with patch.object(client,'Connection',return_value=remote), patch.object(client,'watch_disconnect',return_value=nullcontext()):
                    relay.handle_request()
                self.assertNotIn(('Transfer-Encoding','chunked'),[call.args for call in relay.send_header.call_args_list])
                self.assertEqual(relay.wfile.getvalue(),b'')
                response.read.assert_not_called()

    def test_api_invalid_path_names_the_request_instead_of_blaming_the_companion(self):
        config = {'version':1,'socket':str(self.companion.socket),'repositories':self.companion.repositories}
        with self.assertRaisesRegex(ValueError,'method.*path') as caught:
            client.api(['GET','bad path'],config)
        self.assertIn('bad path',str(caught.exception))
        self.assertNotIn('Cannot open',str(caught.exception))

    def test_missing_token_has_a_host_setup_command_and_no_git_prompt(self):
        self.companion.store.forget(next(iter(self.companion.repositories)))
        result = self.command('git', 'ls-remote', 'factory::' + self.repo['url'], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('repository-login fixture', result.stderr)
        self.assertNotIn('Username for', result.stderr)
