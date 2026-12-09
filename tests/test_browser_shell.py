"""Host controls: real HTTP boundaries and shared CLI previews, no live sandbox."""
import asyncio
import json
import os
import fcntl
import io
import subprocess
import socket
import shutil
import time
import sys
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_sandbox_factory import settings_jobs, browser_editor, browser_shell, editor_settings, operations, settings_plan
from ai_sandbox_factory.sandbox_options import write_json


class ShellFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='factory-shell-test-')
        self.addCleanup(self.temporary.cleanup)
        self.locks = Path(self.temporary.name)/'locks'
        self.locks.mkdir()
        lock_patch = patch.object(browser_shell.operation_locks,'private_runtime_dir',return_value=self.locks)
        lock_patch.start(); self.addCleanup(lock_patch.stop)
        def private_command(state,*args):
            code = ('import sys; from pathlib import Path; from ai_sandbox_factory import operation_locks; '
                    'root=Path(sys.argv.pop(1)); operation_locks.private_runtime_dir=lambda:root; '
                    'from ai_sandbox_factory.cli import main; main()')
            return [sys.executable,'-c',code,str(self.locks),'--state-dir',str(Path(state).parent),*args]
        command_patch = patch.object(browser_shell,'command',side_effect=private_command)
        command_patch.start(); self.addCleanup(command_patch.stop)
        self.state = Path(self.temporary.name) / 'example'
        self.state.mkdir()
        self.config = {'name': 'example', 'engine': 'podman', 'network': 'allowlist', 'options': {}, 'model_providers': []}
        write_json(self.state / 'config.json', self.config)
        (self.state / 'allowlist.txt').write_text('example.test:443\n')
        write_json(self.state / 'editor-address.json', {'address': '127.0.0.1', 'port': 12345})
        self.shell = browser_shell.Shell(self.state)
        self.server = await asyncio.start_server(self.shell.handle, '127.0.0.1', 0)
        self.host = f'127.0.0.1:{self.server.sockets[0].getsockname()[1]}'
        self.shell.url = 'http://' + self.host
        self.headers = {'Host': self.host, 'Origin': self.shell.url, 'Content-Type': 'application/json',
                        'Authorization': 'Bearer ' + self.shell.bearer}

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*list(self.shell.tasks))
        self.shell.request_service.close()

    async def request(self, path='/state', body=None, *, headers=None, method='POST', raw=None):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.server.sockets[0].getsockname()[1])
        data = raw if raw is not None else json.dumps(body or {}).encode()
        fields = self.headers if headers is None else headers
        writer.write((f'{method} {path} HTTP/1.1\r\n' + ''.join(f'{key}: {value}\r\n' for key,value in fields.items()) +
                      f'Content-Length: {len(data)}\r\n\r\n').encode() + data)
        await writer.drain()
        reply = await reader.read()
        writer.close()
        await writer.wait_closed()
        head, content = reply.split(b'\r\n\r\n', 1)
        return int(head.split(b' ')[1]), head.decode(), content


class ShellCase(ShellFixture):
    async def test_host_only_settings_are_rejected_in_single_and_grouped_toolbar_previews(self):
        original=(self.state/'config.json').read_bytes()
        with patch.object(operations.Service,'preview_settings') as preview:
            for section in ('editor','environment','advisors','document-search','communications'):
                form={'section':section,'values':{}}
                for body in (form,{'sections':[{'section':'resources','values':{'memory':'8g'}},form]}):
                    with self.subTest(body=body):
                        code,_,reply=await self.request('/preview',body)
                        self.assertEqual(code,400,reply)
                        self.assertIn('host Factory manager',json.loads(reply)['error'])
                        self.assertNotIsInstance(self.shell.plan,dict)
            preview.assert_not_called()
        self.assertEqual((self.state/'config.json').read_bytes(),original)
        # Retain a real public toolbar preparation alongside each refusal.
        code,_,reply=await self.request('/preview',{'section':'resources','values':{'memory':'8g'}})
        self.assertEqual(code,200,reply)
        self.assertIn('memory',self.shell.plan['changes'])

    async def test_speech_discovery_is_authenticated_finite_and_keeps_provider_errors(self):
        from ai_sandbox_factory import voice_input
        body = {'source': 'local', 'port': '8081', 'url': ''}
        with patch.object(voice_input, 'catalogue', return_value=['fixture-asr']) as catalogue:
            code, _, reply = await self.request('/voice-models', body)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(reply), {'models': ['fixture-asr']})
            catalogue.assert_called_once_with('local', port='8081', url='')
            for headers, expected in (({key: value for key, value in self.headers.items() if key != 'Authorization'}, 403),
                                      ({**self.headers, 'Origin': 'https://different.example'}, 400)):
                code, _, _ = await self.request('/voice-models', body, headers=headers)
                self.assertEqual(code, expected)
            self.assertEqual(catalogue.call_count, 1)
        with patch.object(voice_input, 'catalogue', side_effect=ValueError('Speech discovery HTTP 503: fixture restarting. Retry.')):
            code, _, reply = await self.request('/voice-models', body)
            self.assertEqual(code, 400)
            self.assertIn('HTTP 503: fixture restarting', json.loads(reply)['error'])
        code, _, _ = await self.request('/voice-models', {**body, 'key': 'forbidden'})
        self.assertEqual(code, 400)

    async def test_authenticated_state_and_static_response_headers(self):
        code, head, body = await self.request()
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)['network'], 'allowlist')
        self.assertNotIn(self.shell.bearer, body.decode())
        for route in ('/', '/panel.js', '/panel.css', '/brand.css', '/missing'):
            code, head, body = await self.request(route, method='GET', headers={'Host': self.host})
            self.assertEqual(code, 404 if route == '/missing' else 200)
            for expected in ("frame-ancestors 'none'", 'X-Frame-Options: DENY', 'Cache-Control: no-store',
                             'Cross-Origin-Opener-Policy: same-origin', 'Referrer-Policy: no-referrer'):
                self.assertIn(expected, head)
            self.assertNotIn(self.shell.bearer, body.decode())

    async def test_public_toolbar_document_allows_navigation_but_not_cross_site_controls_or_frames(self):
        navigation = {'Host': self.host, 'Sec-Fetch-Site': 'cross-site',
                      'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}
        code, head, body = await self.request('/', method='GET', headers=navigation, raw=b'')
        self.assertEqual(code, 200, body.decode())
        self.assertIn('X-Frame-Options: DENY', head)
        self.assertFalse(self.shell.bearer.encode() in body, 'Public HTML exposed control authority')
        code, _, body = await self.request('/', method='GET', headers={**navigation, 'Sec-Fetch-Site': 'same-site'}, raw=b'')
        self.assertEqual(code, 200, body.decode())
        for target, fields in (
                ('/panel.js', navigation), ('/?unexpected=1', navigation),
                ('/', {**navigation, 'Sec-Fetch-Dest': 'iframe'}),
                ('/', {**navigation, 'Sec-Fetch-Mode': 'cors', 'Sec-Fetch-Dest': 'empty'}),
                ('/', {**navigation, 'Upgrade': 'websocket'}),
                ('/', {**navigation, 'Forwarded': 'host=unrelated.example'}),
                ('/', {**navigation, 'Transfer-Encoding': 'chunked'}),
                ('/', {**navigation, 'Origin': 'null'}),
                ('/', {**navigation, 'Origin': 'https://unrelated.example'})):
            code, _, body = await self.request(target, method='GET', headers=fields, raw=b'')
            self.assertEqual(code, 400, body.decode())
        code, _, body = await self.request('/', method='GET', headers=navigation, raw=b'{}')
        self.assertEqual(code, 400, body.decode())
        code, _, body = await self.request('/pair', {'code': self.shell.pair().split('#pair=')[1]},
            headers={**navigation, 'Origin': 'https://unrelated.example', 'Content-Type': 'application/json'})
        self.assertEqual(code, 400, body.decode())

    async def test_search_review_never_returns_entered_keys(self):
        from ai_sandbox_factory import browser_features
        from ai_sandbox_factory.sandbox_options import options
        self.config['options'] = options({'web_access':{'providers':{'brave':{'has_key':True}}}})
        write_json(self.state / 'config.json', self.config)
        values = dict(api_key='synthetic-search-secret',settings_revision=browser_features.revision(self.config['options']['web_access']))
        with patch.object(operations.sandbox,'inspect',return_value={'State':{'Running':True}}):
            code,_,body = await self.request('/preview',dict(section='search-provider:brave',values=values))
        self.assertEqual(code,200,body)
        self.assertNotIn('synthetic-search-secret',body.decode())
        self.assertEqual(json.loads(body)['runtime_effect'],'credentials')
        self.assertEqual(self.shell.plan['web_keys'],{'brave':'synthetic-search-secret'})
        with patch.object(browser_editor,'runtime',return_value=None):
            code,_,body = await self.request('/state')
        self.assertNotIn('synthetic-search-secret',body.decode())

    async def test_skill_discovery_is_authenticated_and_uses_real_cli_results(self):
        source = self.state.parent / 'source'; source.mkdir()
        (source / 'SKILL.md').write_text('---\nname: example-skill\ndescription: Example\n---\nUse it.\n')
        body = dict(source=str(source),ref='')
        for changes in ({'Authorization':''},{'Origin':'http://editor.invalid'}):
            code,_,_ = await self.request('/skills-discover',body,headers={**self.headers,**changes})
            self.assertIn(code,(400,403))
        code,_,result = await self.request('/skills-discover',body)
        self.assertEqual(code,200,result)
        descriptor = json.loads(result)
        identifier = descriptor['fields'][0]['choices'][0][1]
        self.assertNotIn('"path"',result.decode())
        code,_,review = await self.request('/preview',dict(section=descriptor['id'],values=dict(selected=[identifier])))
        self.assertEqual(code,200,review)
        self.assertEqual(json.loads(review)['runtime_effect'],'replace')
        self.assertTrue(any('Builds the replacement' in note for note in json.loads(review)['notes']))
        self.assertEqual(self.shell.plan['skill_import']['rows'][0]['name'],'example-skill')
        code,_,_ = await self.request('/preview',dict(section=descriptor['id'],values=dict(selected=['not-reviewed'])))
        self.assertEqual(code,400)

    async def test_new_discovery_cancels_old_work_and_cannot_publish_old_results(self):
        entered, cancelled = asyncio.Event(),asyncio.Event()
        async def discover(source,ref):
            if source == 'first':
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return [dict(id='second',name='second',folder='.',commit='local',digest='digest',description='Second')]
        with patch.object(self.shell,'discover_skills',side_effect=discover):
            first = asyncio.create_task(self.request('/skills-discover',dict(source='first',ref='')))
            await asyncio.wait_for(entered.wait(),10)
            code,_,_ = await self.request('/skills-discover',dict(source='second',ref=''))
            self.assertEqual(code,200)
            code,_,body = await first
        self.assertEqual(code,400,body)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.shell.skill_discovery['source'],'second')

    def observe_discovery_communication(self):
        entered = asyncio.Event()
        communicate = asyncio.subprocess.Process.communicate

        async def observed(process, *args, **kwargs):
            entered.set()
            return await communicate(process, *args, **kwargs)

        self.enterContext(patch.object(asyncio.subprocess.Process, 'communicate', observed))
        return entered

    async def test_cancel_while_discovery_starts_reaps_its_git_helper(self):
        marker = self.state / 'git-running'
        stop = self.state / 'release-helper'
        git = self.state / 'git'
        git.write_text(f'''#!{sys.executable}
import fcntl, os, time
from pathlib import Path
marker = Path({str(marker)!r})
with marker.with_suffix('.starting').open('w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    lock.write(str(os.getppid()))
    lock.flush()
    Path(lock.name).replace(marker)
    while not Path({str(stop)!r}).exists():
        time.sleep(.02)
''')
        git.chmod(0o700)
        loop = asyncio.get_running_loop()
        connect = loop.connect_read_pipe
        attaching, release = asyncio.Event(), asyncio.Event()

        async def connect_pipe(factory, pipe):
            result = await connect(factory, pipe)
            attaching.set()
            await release.wait()
            return result

        with patch.dict(os.environ, {'PATH': str(self.state) + os.pathsep + os.environ['PATH']}), \
             patch.object(loop, 'connect_read_pipe', connect_pipe):
            task = asyncio.create_task(self.shell.discover_skills('https://example.test/skills.git', ''))
            try:
                async with asyncio.timeout(10):
                    await attaching.wait()
                    while not marker.exists():
                        if task.done():
                            await task
                        await asyncio.sleep(.02)
                cli_pid = int(marker.read_text())
                task.cancel()
                await asyncio.sleep(0)  # Deliver each cancellation while pipe attachment is gated.
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertTrue(list(browser_shell.directory(self.state).glob('skill-discovery-*')))
                release.set()
                done, _ = await asyncio.wait({task}, timeout=10)
                self.assertIn(task, done, 'Cancellation did not release the Git helper and its inherited pipes')
                with self.assertRaises(asyncio.CancelledError):
                    await task
                with self.assertRaises(ProcessLookupError):
                    os.kill(cli_pid, 0)
                with marker.open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(list(browser_shell.directory(self.state).glob('skill-discovery-*')), [])
            finally:
                stop.touch()
                release.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_discovery_cancellation_reaps_a_stubborn_process_and_its_staging(self):
        source = self.state.parent / 'source'; source.mkdir()
        marker = self.state / 'discovery-started'
        code = ('import os,signal,time; from pathlib import Path; '
                'signal.signal(signal.SIGTERM,signal.SIG_IGN); '
                f'Path({str(marker)!r}).write_text(str(os.getpid())); '
                'Path(os.environ["TMPDIR"],"staged-source").write_text("fixture"); time.sleep(120)')
        communicating = self.observe_discovery_communication()
        with patch.object(browser_shell,'command',return_value=[sys.executable,'-c',code]):
            task = asyncio.create_task(self.shell.discover_skills(str(source),''))
            try:
                async with asyncio.timeout(10):
                    await communicating.wait()
                    while not marker.exists():
                        await asyncio.sleep(.02)
                pid = int(marker.read_text())
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid,0)
                self.assertEqual(list(browser_shell.directory(self.state).glob('skill-discovery-*')),[])
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)

    async def test_discovery_repeated_cancellation_still_reaps_before_staging_cleanup(self):
        source = self.state.parent / 'source';source.mkdir()
        marker,terminated = self.state / 'started',self.state / 'terminated'
        code = ('import os,signal,time; from pathlib import Path; '
                f'signal.signal(signal.SIGTERM,lambda *args:Path({str(terminated)!r}).touch()); '
                f'Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(120)')
        communicating = self.observe_discovery_communication()
        with patch.object(browser_shell,'command',return_value=[sys.executable,'-c',code]):
            task = asyncio.create_task(self.shell.discover_skills(str(source),''))
            try:
                async with asyncio.timeout(10):
                    await communicating.wait()
                    while not marker.exists():await asyncio.sleep(.02)
                task.cancel()
                async with asyncio.timeout(10):
                    while not terminated.exists():await asyncio.sleep(.02)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task
                with self.assertRaises(ProcessLookupError):os.kill(int(marker.read_text()),0)
                self.assertEqual(list(browser_shell.directory(self.state).glob('skill-discovery-*')),[])
            finally:
                if not task.done():
                    task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_cancel_invalidates_its_owner_before_a_process_is_spawned(self):
        self.shell.discovery_owner = object()
        self.shell.discovery_request = 'waiting-for-previous-cleanup'
        self.shell.discovery_task = None
        code,_,_ = await self.request('/skills-cancel',{'request':'waiting-for-previous-cleanup'})
        self.assertEqual(code,200)
        self.assertIsNone(self.shell.discovery_owner)

    async def test_editor_revision_identifies_ready_lifetime_without_exposing_control_token(self):
        import hashlib
        token = 'synthetic-editor-control-token'
        with patch.object(browser_editor,'runtime',return_value={'url':'http://127.0.0.1:12345','token':token}):
            first = await self.shell.snapshot()
        self.assertEqual(first['editor_revision'],hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token,json.dumps(first))
        with patch.object(browser_editor,'runtime',return_value=None):
            missing = await self.shell.snapshot()
        self.assertIsNone(missing['editor_revision'])
        with patch.object(browser_editor,'runtime',return_value={'url':first['editor'],'token':token+'-replacement'}):
            replaced = await self.shell.snapshot()
        self.assertEqual(replaced['editor'],first['editor'])
        self.assertNotEqual(replaced['editor_revision'],first['editor_revision'])

    async def test_completed_job_snapshot_includes_its_saved_settings(self):
        entered, release = threading.Event(), threading.Event()
        def editor_runtime(state):
            entered.set()
            release.wait()
        with patch.object(browser_editor, 'runtime', editor_runtime):
            reading = asyncio.create_task(self.shell.snapshot())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 10))
                write_json(self.state / 'config.json', {**self.config, 'network':'unrestricted'})
                write_json(browser_shell.directory(self.state) / 'job.json', {'id':'network', 'status':'succeeded'})
            finally:
                release.set()
            snapshot = await reading
        self.assertEqual(snapshot['job']['status'], 'succeeded')
        self.assertEqual(snapshot['network'], 'unrestricted')
        network = next(group for group in snapshot['controls'] if group['id'] == 'network')
        self.assertEqual(network['fields'][0]['value'], 'unrestricted')

    async def test_settings_download_uses_saved_sandbox_and_existing_auth_boundary(self):
        from ai_sandbox_factory import sandbox, settings_archive, settings_transfer
        self.config.update(profile=sandbox.snapshot_profile(
            sandbox.load_profile(str(sandbox.ROOT / 'profiles/base')), self.state),
            workspace='/sender/project', subagents=False, primary_agent='pi')
        write_json(self.state / 'config.json', self.config)
        (self.state / 'private-key').write_text('PRIVATE_SENTINEL')
        expected = io.BytesIO()
        result = settings_transfer.export(self.state, expected)
        for changes in ({'Authorization': ''}, {'Origin': 'http://editor.invalid'}, {'Host': 'evil.invalid'}):
            code, _, _ = await self.request('/export-settings', headers={**self.headers, **changes})
            self.assertIn(code, (400, 403))
        code, _, content = await self.request('/export-settings', {'name': 'another-sandbox'})
        self.assertEqual(code, 400)
        self.assertIn('accepts no other values', json.loads(content)['error'])
        code, headers, content = await self.request('/export-settings')
        self.assertEqual(code, 200, content)
        self.assertIn('Content-Type: application/zip', headers)
        self.assertIn("filename*=UTF-8''example-settings.zip", headers)
        self.assertIn('Cache-Control: no-store', headers)
        self.assertEqual(content, expected.getvalue())
        archive = self.state.parent / 'download.zip'
        archive.write_bytes(content)
        with settings_archive.open_settings(archive, expected_digest=result['sha256']) as opened:
            self.assertEqual(settings_transfer.inspect(opened)['software'], 'base')
            self.assertNotIn('/sender/project', json.dumps(opened.settings))
        with browser_shell.operation_locks.sandbox('example', 'update'):
            code, _, content = await self.request('/export-settings')
        self.assertEqual(code, 400)
        self.assertIn('another Factory operation', json.loads(content)['error'])

    async def test_cancelled_export_joins_writer_before_closing_archive(self):
        started = threading.Event()
        release = threading.Event()
        streams = []
        def export(service, name, stream):
            streams.append(stream)
            started.set()
            release.wait()
            stream.write(b'completed')
            return {'notices': []}
        with patch.object(operations.Service, 'export_settings', export):
            task = asyncio.create_task(self.shell.export_settings(None))
            try:
                await asyncio.to_thread(started.wait)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertFalse(streams[0].closed)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(streams[0].closed)

    async def test_wrong_host_origin_cookie_and_bearer_cannot_control(self):
        for changes in ({'Host': 'evil.example'}, {'Origin': 'http://evil.example'}, {'Origin': ''},
                        {'Authorization': ''}, {'Authorization': 'Bearer wrong'},
                        {'Authorization': '', 'Cookie': 'code-server-session=synthetic'},
                        {'Content-Type': 'text/plain'}, {'Sec-Fetch-Site': 'cross-site'}):
            with self.subTest(changes=changes):
                code, head, body = await self.request(headers={**self.headers, **changes})
                self.assertIn(code, (400, 403))
                self.assertIn('error', json.loads(body))
                self.assertNotIn('Access-Control-Allow-Origin', head)
        self.assertEqual((await self.request(method='OPTIONS'))[0], 404)

    async def test_pairing_is_one_use_and_new_code_revokes_previous(self):
        old = self.shell.pair().split('pair=')[1]
        code = self.shell.pair().split('pair=')[1]
        headers = {key:value for key,value in self.headers.items() if key != 'Authorization'}
        self.assertEqual((await self.request('/pair', {'code':old}, headers=headers))[0], 403)
        status, _, body = await self.request('/pair', {'code':code}, headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['token'], self.shell.bearer)
        self.assertEqual((await self.request('/pair', {'code':code}, headers=headers))[0], 403)

    async def test_profile_fork_and_editable_review_through_authenticated_host(self):
        from ai_sandbox_factory import sandbox
        external = tempfile.TemporaryDirectory(prefix='factory-profile-project-')
        self.addCleanup(external.cleanup)
        workspace = Path(external.name) / 'workspace'
        workspace.mkdir()
        folder = Path(external.name) / 'editable'
        base = sandbox.snapshot_profile(sandbox.load_profile(str(sandbox.ROOT / 'profiles/base')), self.state)
        self.config.update(workspace=str(workspace), profile=base)
        write_json(self.state / 'config.json', self.config)

        async def preview(values):
            code, _, body = await self.request('/preview', {'section':'profile', 'values':values})
            return code, json.loads(body)

        control = next(row for row in (await self.shell.snapshot())['controls'] if row['id'] == 'profile')
        self.assertEqual(control['action'], 'profile-fork')
        self.assertFalse(Path(control['fields'][0]['value']).is_relative_to(workspace))
        for values in ({}, {'destination':''}, {'destination':str(folder), 'revision':'injected'},
                       {'destination':str(workspace / 'invalid')}):
            code, error = await preview(values)
            self.assertEqual(code, 400, error)
        with browser_shell.operation_locks.sandbox('example', 'hold'):
            code, error = await preview({'destination': str(folder)})
            self.assertEqual(code, 400)
            self.assertIn('another Factory operation', error['error'])
        code, plan = await preview({'destination': str(folder)})
        self.assertEqual(code, 200, plan)
        self.assertEqual(plan['runtime_effect'], 'replace')
        self.assertIn(str(folder), plan['notes'][0])
        self.assertFalse(folder.exists())
        self.assertEqual(plan['operation'], 'profile-fork')
        self.assertEqual(self.shell.plan['destination'], str(folder))

        shutil.copytree(base['path'], folder)
        self.config['editable_profile'] = {'path': str(folder)}
        write_json(self.state / 'config.json', self.config)
        code, _, body = await self.request('/apply', {'plan':plan['id']})
        self.assertEqual(code, 400)
        self.assertIn('changed after review', json.loads(body)['error'])
        control = next(row for row in (await self.shell.snapshot())['controls'] if row['id'] == 'profile')
        self.assertEqual((control['action'], control['folder'], control['fields']), ('profile-apply', str(folder), []))
        self.assertEqual((await preview({'destination': str(folder)}))[0], 400)
        with patch.object(operations.Service, 'command', lambda service,*args: browser_shell.command(self.state,*args)):
            code, plan = await preview({})
            self.assertEqual(code, 200, plan)
            self.assertEqual((plan['operation'], plan['runtime_effect']), ('profile-apply', 'none'))
            with (folder / 'profile.md').open('a') as file:
                file.write('Changed fixture instructions.\n')
            code, plan = await preview({})
        self.assertEqual(code, 200, plan)
        self.assertEqual(plan['runtime_effect'], 'replace')
        self.assertEqual(plan['changes'], ['Changed: profile.md'])
        self.assertIn('+Changed fixture instructions.', plan['diff'])
        self.assertEqual(plan['added_services'], [])
        self.assertNotIn('profile_revision', plan)
        with (folder / 'profile.md').open('a') as file:
            file.write('Unreviewed edit.\n')
        cli = browser_shell.command(self.state, 'profile-apply', 'example', '--revision', self.shell.plan['profile_revision'],
                                    '--apply-gate', str(self.state / 'gate'), '--settings-revision', self.shell.plan['revision'])
        result = await asyncio.to_thread(subprocess.run, cli, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('changed after review', result.stderr)
        for operation, flags in (('profile-fork', ['--directory', str(folder)]),
                                 ('profile-apply', ['--revision', self.shell.plan['profile_revision']])):
            with self.subTest(operation=operation):
                cli = browser_shell.command(self.state, operation, 'example', *flags,
                                            '--apply-gate', str(self.state / 'gate'), '--settings-revision', 'stale')
                result = await asyncio.to_thread(subprocess.run, cli, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Settings for example changed after review', result.stderr)

    async def test_real_cli_preview_and_revision_reject_changed_config(self):
        code, _, body = await self.request('/preview', {'section':'network','values':{'network':'unrestricted'}})
        self.assertEqual(code, 200, body)
        plan = json.loads(body)
        self.assertNotIn('changes',plan)
        self.assertEqual(self.shell.plan['changes'], {'network':'unrestricted','allowlist':''})
        self.assertIn('Clears the additional allowed destinations.', plan['notes'])
        write_json(self.state / 'config.json', {**self.config, 'memory':'4g'})
        with patch.object(browser_shell, 'start_job') as start:
            code, _, body = await self.request('/apply', {'plan':plan['id']})
            self.assertEqual(code, 400)
            self.assertIn('changed after review', json.loads(body)['error'])
            start.assert_not_called()

    async def test_noop_and_out_of_scope_fields_never_start_job(self):
        code, _, body = await self.request('/preview', {'section':'network','values':{'network':'allowlist'}})
        plan = json.loads(body)
        self.assertEqual(code, 200, plan)
        self.assertEqual(plan['notes'], ['No network mode settings changed.'])
        with patch.object(browser_shell, 'start_job') as start:
            self.assertEqual((await self.request('/apply', {'plan':plan['id']}))[0], 200)
            self.assertEqual((await self.request('/apply', {'plan':plan['id'], 'network':'unrestricted'}))[0], 400)
            start.assert_not_called()
        for data in ({'network':'typo'}, {'network':[]}, {'name':'other','network':'unrestricted'}, {'command':'rm'}):
            self.assertEqual((await self.request('/preview', data))[0], 400)

    async def test_overlapping_preview_does_not_publish_old_result(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def preview(body):
            if body['values']['network'] == 'allowlist':
                started.set()
                await release.wait()
            return {'id':body['values']['network'],'notes':[],'title':'Network mode','runtime_effect':'replace'}
        with patch.object(self.shell, 'preview', side_effect=preview):
            old = asyncio.create_task(self.request('/preview', {'section':'network','values':{'network':'allowlist'}}))
            await started.wait()
            self.assertEqual((await self.request('/preview', {'section':'network','values':{'network':'unrestricted'}}))[0], 200)
            release.set()
            self.assertEqual((await old)[0], 400)
            self.assertEqual(self.shell.plan['id'], 'unrestricted')

    async def test_authentication_precedes_body_and_long_rules_have_no_artificial_cap(self):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.server.sockets[0].getsockname()[1])
        writer.write(f'POST /preview HTTP/1.1\r\nHost: {self.host}\r\nOrigin: {self.shell.url}\r\nContent-Type: application/json\r\nContent-Length: 999999\r\n\r\n'.encode())
        await writer.drain()
        response = await asyncio.wait_for(reader.read(),2)
        self.assertIn(b'403',response)
        writer.close(); await writer.wait_closed()
        rules = '\n'.join(f'host-{i}.example.test:443' for i in range(1000))
        code, _, body = await self.request('/preview',{'section':'destinations','values':{'allowlist':rules}})
        self.assertEqual(code,200,body)
        self.assertEqual(self.shell.plan['changes']['allowlist'],rules)

    async def test_package_cli_preview_and_failure_leave_a_new_review_possible(self):
        code, _, body = await self.request('/preview',{'section':'packages','values':{'packages':'jq, ripgrep'}})
        self.assertEqual(code,200,body)
        plan=json.loads(body)
        self.assertEqual(plan['packages'],['jq','ripgrep'])
        with patch.object(browser_shell,'start_job',side_effect=OSError('disk full')):
            code, _, body = await self.request('/apply',{'plan':plan['id']})
        self.assertEqual(code,400)
        self.assertIn('disk full',json.loads(body)['error'])
        code, _, body = await self.request('/preview',{'section':'packages','values':{'packages':'jq'}})
        self.assertEqual(code,200,body)


class JobReceipt(unittest.TestCase):
    def test_pre_upgrade_worker_invocation_without_stdin_remains_valid(self):
        with patch.object(sys,'argv',['browser_shell','apply','/tmp/example','revision','123']), \
                patch.object(sys,'stdin',io.StringIO('')),patch.object(browser_shell,'run_job') as run:
            browser_shell.main()
        run.assert_called_once_with(Path('/tmp/example'),'revision',123,{},[])
    def test_aws_workspace_replacement_reconnects_but_client_restart_does_not(self):
        for changes, effect in (({'expected_aws_installation':'restart'}, 'replace'),
                                ({'native_approval':'manual'}, 'restart')):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / 'example'; state.mkdir()
                write_json(state / 'config.json', {'network':'unrestricted'})
                (state / 'allowlist.txt').touch()
                plan = {'operation':'update', 'revision':'fixture', 'runtime_effect':'restart', 'changes':changes}
                with patch.object(browser_shell.subprocess, 'Popen'):
                    browser_shell.start_job(state, plan)
                job = json.loads((browser_shell.directory(state) / 'job.json').read_text())
                self.assertEqual(job['effect'], effect)

    def test_profile_jobs_use_reviewed_cli_arguments_and_keep_review_contents_out_of_receipt(self):
        for operation, inputs, flags in (
                ('profile-fork', {'destination': '/tmp/profile copy'}, ['--directory', '/tmp/profile copy']),
                ('profile-apply', {'profile_revision': '0123456789abcdef'}, ['--revision', '0123456789abcdef'])):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as temporary:
                state = Path(temporary) / 'example'
                state.mkdir()
                write_json(state / 'config.json', {'network': 'unrestricted'})
                (state / 'allowlist.txt').touch()
                plan = {'operation': operation, **inputs, 'revision': 'settings-revision',
                        'runtime_effect': 'replace', 'diff': 'synthetic profile contents', 'changes': ['profile.md']}
                with patch.object(browser_shell.subprocess, 'Popen'):
                    browser_shell.start_job(state, plan)
                directory = browser_shell.directory(state)
                self.assertEqual(json.loads((directory / 'request.json').read_text()), {'operation': operation, **inputs})
                self.assertFalse((directory / 'changes.json').exists())
                with (directory / 'job.lock').open('a+') as lock, patch.object(browser_shell.subprocess, 'run') as run:
                    run.return_value.returncode = 0
                    browser_shell.run_job(state, plan['revision'], os.dup(lock.fileno()))
                self.assertEqual(run.call_args.args[0], browser_shell.command(
                    state, operation, 'example', '--settings-revision', plan['revision'], *flags))
                job = json.loads((directory / 'job.json').read_text())
                self.assertEqual((job['status'], job['effect']), ('succeeded', 'replace'))

    def test_package_failure_keeps_cause_without_nested_cli_error_prefixes(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)
            directory=browser_shell.directory(state)
            write_json(directory/'job.json',{'id':'synthetic','status':'running','title':'Install system packages'})
            write_json(directory/'request.json',{'operation':'install-system-packages','packages':['missing-package']})
            (directory/'job.log').write_text('Error: Update command exited with status 1: Error: APT could not install missing-package (exit 100).\n')
            with (directory/'job.lock').open('a+') as lock, \
                 patch.object(browser_shell.subprocess,'run',return_value=subprocess.CompletedProcess([],1)):
                browser_shell.run_job(state,'revision',os.dup(lock.fileno()))
            job=browser_shell.job_status(state)
            self.assertEqual(job['error'],'Install system packages failed (exit 1). APT could not install missing-package (exit 100).')
            self.assertIn('Update command exited',job['output'])

    def test_worker_death_does_not_report_completion_while_cli_child_runs(self):
        with tempfile.TemporaryDirectory(prefix='factory-job-receipt-') as folder:
            state=Path(folder)
            directory=browser_shell.directory(state)
            write_json(directory/'job.json',{'id':'synthetic','status':'running'})
            write_json(directory/'request.json',{'operation':'update'})
            child_code = ('import pathlib,time,sys; root=pathlib.Path(sys.argv[1]); '
                '(root/"started").write_text("ready"); '
                '\nwhile not (root/"release").exists(): time.sleep(.02)\n'
                '(root/"finished").write_text("done")')
            runner_code = ('import sys; from pathlib import Path; from ai_sandbox_factory import browser_shell, settings_jobs; '
                'state=Path(sys.argv[1]); child=sys.argv[3]; '
                'settings_jobs.command=lambda state,*args:[sys.executable,"-c",child,str(state)]; '
                'browser_shell.run_job(state,"revision",int(sys.argv[2]))')
            def milestone(name):
                deadline=time.monotonic()+10
                while not (state/name).exists() and time.monotonic()<deadline: time.sleep(.02)
                self.assertTrue((state/name).exists(),name)
            with (directory/'job.lock').open('a+') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                runner=subprocess.Popen([sys.executable,'-c',runner_code,str(state),str(lock.fileno()),child_code],pass_fds=(lock.fileno(),))
            try:
                milestone('started')
                runner.terminate(); runner.wait(timeout=10)
                self.assertEqual(browser_shell.job_status(state)['status'],'running')
            finally:
                (state/'release').touch()
                if runner.poll() is None: runner.terminate(); runner.wait(timeout=10)
            milestone('finished')
            deadline=time.monotonic()+10
            while browser_shell.locked(directory/'job.lock') and time.monotonic()<deadline: time.sleep(.02)
            with patch.object(browser_shell.operation_locks,'in_use',return_value=False):
                status=browser_shell.job_status(state)
            self.assertEqual(status['status'],'interrupted')
            self.assertIn('stopped without reporting a result',status['error'])


class Framing(unittest.TestCase):
    def test_only_toolbar_iframe_entrypoints_are_added(self):
        for path in ('/', '/login?to=%2F', '/other'):
            for dest in ('iframe', 'document'):
                head = f'GET {path} HTTP/1.1\r\nHost: localhost:123\r\nSec-Fetch-Site: same-site\r\nSec-Fetch-Mode: navigate\r\nSec-Fetch-Dest: {dest}\r\n\r\n'.encode()
                if dest == 'iframe' and path != '/other':
                    browser_editor.validate_head(head, 'localhost:123', toolbar_origin='http://localhost:456')
                else:
                    with self.assertRaises(ValueError):
                        browser_editor.validate_head(head, 'localhost:123', toolbar_origin='http://localhost:456')

    def test_csp_keeps_other_directives_and_http_delimiters(self):
        result = browser_editor.frame_ancestors(['HTTP/1.1 200 OK', 'X-Frame-Options: SAMEORIGIN',
            "Content-Security-Policy: script-src 'self'; frame-ancestors *", '', ''], ['http://localhost:123'])
        self.assertEqual(result, ['HTTP/1.1 200 OK', "Content-Security-Policy: script-src 'self'; frame-ancestors 'self' http://localhost:123", '', ''])

    def test_editor_save_keeps_toolbar_address(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            write_json(state/'editor-address.json', {'toolbar_origin':'http://127.0.0.2:123'})
            editor_settings.remember_connection(state, {'address':''}, '127.0.0.2', 456)
            self.assertEqual(browser_shell.origin(state), 'http://127.0.0.2:123')


class OpenOwnership(unittest.TestCase):
    def test_foreground_waits_through_replacement_without_stopping_either_server(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(browser_shell.operation_locks,'sandbox'), \
             patch.object(browser_editor,'runtime',return_value=None), \
             patch.object(browser_shell,'start',return_value=('http://example/#pair=synthetic',True)), \
             patch.object(browser_editor,'open_browser_editor'), \
             patch.object(browser_shell,'locked',side_effect=[True,True,False]), \
             patch.object(browser_editor,'active',side_effect=[False,True]), \
             patch.object(browser_shell.operation_locks,'in_use',return_value=True), \
             patch.object(browser_shell.time,'sleep'), \
             patch.object(browser_shell,'stop') as shell_stop, \
             patch.object(browser_editor,'stop') as editor_stop:
            browser_shell.open_editor({},Path(folder),open_tab=False)
            shell_stop.assert_not_called();editor_stop.assert_not_called()

    def test_foreground_interrupt_stops_under_lifecycle_lock(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(browser_shell.operation_locks,'sandbox') as lock, \
             patch.object(browser_editor,'runtime',return_value=None), \
             patch.object(browser_shell,'start',return_value=('http://example/#pair=synthetic',True)), \
             patch.object(browser_editor,'open_browser_editor'), \
             patch.object(browser_shell,'locked',return_value=True), \
             patch.object(browser_editor,'active',return_value=True), \
             patch.object(browser_shell.operation_locks,'in_use',return_value=False), \
             patch.object(browser_shell.time,'sleep',side_effect=KeyboardInterrupt), \
             patch.object(browser_shell,'stop') as shell_stop, \
             patch.object(browser_editor,'stop') as editor_stop:
            browser_shell.open_editor({},Path(folder),open_tab=False)
            self.assertEqual(lock.call_count,2)
            shell_stop.assert_called_once();editor_stop.assert_called_once()

    def test_failed_repeat_open_keeps_existing_toolbar(self):
        with patch.object(browser_shell.operation_locks, 'sandbox'), \
             patch.object(browser_editor, 'runtime', return_value={'url':'http://example'}), \
             patch.object(browser_shell, 'start', return_value=('http://example/#pair=synthetic', False)), \
             patch.object(browser_shell, 'stop') as stop, \
             patch.object(browser_editor, 'open_browser_editor', side_effect=ValueError('already starting')):
            with self.assertRaisesRegex(ValueError, 'already starting'):
                browser_shell.open_editor({}, Path('/tmp/example'))
            stop.assert_not_called()

    def test_foreground_repeat_open_does_not_own_existing_editor(self):
        with patch.object(browser_shell.operation_locks, 'sandbox') as lock, \
             patch.object(browser_editor, 'runtime', return_value={'url':'http://example'}), \
             patch.object(browser_shell, 'start', return_value=('http://example/#pair=synthetic', False)), \
             patch.object(browser_shell, 'stop') as stop, \
             patch.object(browser_editor, 'open_browser_editor'), \
             patch.object(browser_editor, 'active') as active:
            browser_shell.open_editor({}, Path('/tmp/example'), open_tab=False)
            lock.assert_called_once()
            active.assert_not_called()
            stop.assert_not_called()

    def test_failed_first_open_cleans_only_new_toolbar(self):
        with patch.object(browser_shell.operation_locks, 'sandbox'), \
             patch.object(browser_editor, 'runtime', return_value=None), \
             patch.object(browser_shell, 'start', return_value=('http://example/#pair=synthetic', True)), \
             patch.object(browser_shell, 'stop') as stop, \
             patch.object(browser_editor, 'open_browser_editor', side_effect=ValueError('start failed')):
            with self.assertRaisesRegex(ValueError, 'start failed'):
                browser_shell.open_editor({}, Path('/tmp/example'))
            stop.assert_called_once()


class ServerLifecycle(unittest.TestCase):
    def test_open_after_upgrade_refreshes_only_toolbar_at_its_saved_address(self):
        from urllib.parse import urlsplit
        with tempfile.TemporaryDirectory(prefix='factory-toolbar-upgrade-') as folder:
            state = Path(folder)
            write_json(state / 'editor-address.json',{'automatic_address':'127.0.0.1'})
            try:
                first,started = browser_shell.start(state)
                self.assertTrue(started)
                second,started = browser_shell.start(state)
                self.assertFalse(started)
                self.assertEqual(urlsplit(first).netloc,urlsplit(second).netloc)
                # A pre-upgrade toolbar has no matching source/asset marker.
                (browser_shell.directory(state) / 'server-version.json').unlink()
                with patch.object(browser_editor,'stop') as editor_stop:
                    refreshed,started = browser_shell.start(state)
                self.assertTrue(started)
                self.assertEqual(urlsplit(first).netloc,urlsplit(refreshed).netloc)
                editor_stop.assert_not_called()
            finally:
                browser_shell.stop(state)
    def test_https_shutdown_without_newer_server_abort_api(self):
        original=browser_shell.host_platform.python_command
        def command(*args):
            argv=original(*args)
            argv[3]=('import asyncio; '
                     'hasattr(asyncio.Server,"abort_clients") and delattr(asyncio.Server,"abort_clients"); '
                     +argv[3])
            return argv
        with patch.object(browser_shell.host_platform,'python_command',side_effect=command):
            self.test_https_shutdown_with_unfinished_handshake_and_idle_client()

    def test_https_shutdown_with_unfinished_handshake_and_idle_client(self):
        import ssl
        from urllib.parse import urlsplit
        with tempfile.TemporaryDirectory(prefix='factory-toolbar-tls-') as folder:
            state=Path(folder)
            cert,key=state/'cert.pem',state/'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                            '-subj','/CN=Disposable toolbar test','-keyout',str(key),'-out',str(cert)],
                           check=True,capture_output=True)
            editor_settings.save(state,{'address':'127.0.0.1','password_hash':editor_settings.password_hash('synthetic-tls'),
                                        'certificate':str(cert),'private_key':str(key)})
            clients=[]
            try:
                url,_=browser_shell.start(state)
                parsed=urlsplit(url)
                clients.append(socket.create_connection((parsed.hostname,parsed.port)))
                context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname=False
                context.verify_mode=ssl.CERT_NONE
                tls=context.wrap_socket(socket.create_connection((parsed.hostname,parsed.port)),server_hostname='localhost')
                clients.append(tls)
                tls.sendall(b'GET / HTTP/1.1\r\n')
                browser_shell.stop(state)
                self.assertFalse(browser_shell.locked(state/'browser-controls'/'server.lock'))
            finally:
                for client in clients: client.close()
                browser_shell.stop(state)

    def test_idle_http_and_ipc_connections_do_not_delay_shutdown(self):
        with tempfile.TemporaryDirectory(prefix='factory-toolbar-idle-') as folder:
            state=Path(folder)
            write_json(state/'editor-address.json',{'automatic_address':'127.0.0.1'})
            idle_ipc=socket.socket(socket.AF_UNIX)
            idle_http=None
            try:
                url,_=browser_shell.start(state)
                from urllib.parse import urlsplit
                parsed=urlsplit(url)
                idle_http=socket.create_connection((parsed.hostname,parsed.port))
                idle_http.sendall(b'GET / HTTP/1.1\r\n')
                idle_ipc.connect(str(browser_shell.host_platform.control_path(state/'browser-controls')))
                browser_shell.stop(state)
                self.assertFalse(browser_shell.locked(state/'browser-controls'/'server.lock'))
            finally:
                idle_ipc.close()
                if idle_http: idle_http.close()
                browser_shell.stop(state)

    def test_unreachable_control_reports_a_verified_process_recovery_step(self):
        with tempfile.TemporaryDirectory() as folder:
            state=Path(folder)
            path=browser_shell.directory(state)
            (path/'server.pid').write_text('12345')
            with (path/'server.lock').open('a+') as held, \
                 patch.object(browser_shell,'control',side_effect=ConnectionRefusedError('synthetic refused')):
                fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
                for action in (browser_shell.start,browser_shell.stop):
                    with self.assertRaises(ValueError) as raised: action(state)
                    self.assertIn('synthetic refused',str(raised.exception))
                    self.assertIn('ps -p 12345',str(raised.exception))
                    self.assertIn('kill -TERM 12345',str(raised.exception))

    def test_port_collision_retains_actual_address_and_error(self):
        with tempfile.TemporaryDirectory(prefix='factory-toolbar-collision-') as folder, socket.socket() as listener:
            state=Path(folder)
            listener.bind(('127.0.0.1',0));listener.listen()
            port=listener.getsockname()[1]
            write_json(state/'editor-address.json',{'automatic_address':'127.0.0.1','toolbar_origin':f'http://127.0.0.1:{port}'})
            with self.assertRaises(ValueError) as raised: browser_shell.start(state)
            self.assertIn('address already in use',str(raised.exception).lower())
            self.assertIn(str(port),str(raised.exception))
            self.assertIn('Open again',str(raised.exception))
            self.assertFalse(browser_shell.locked(browser_shell.directory(state)/'server.lock'))

    def test_custom_address_does_not_replace_the_saved_automatic_address(self):
        with tempfile.TemporaryDirectory(prefix='factory-toolbar-address-') as folder:
            state=Path(folder)
            write_json(state/'editor-address.json',{'automatic_address':'127.0.0.2','address':'127.0.0.2','port':0})
            editor_settings.save(state,{'address':'127.0.0.1','password_hash':editor_settings.password_hash('synthetic-address-test')})
            try:
                url,started=browser_shell.start(state)
                self.assertTrue(started)
                self.assertIn('127.0.0.1',url)
                saved=json.loads((state/'editor-address.json').read_text())
                self.assertEqual(saved['automatic_address'],'127.0.0.2')
                browser_shell.stop(state)
                editor_settings.save(state,{})
                self.assertEqual(editor_settings.connection(state,editor_settings.load(state))[0],'127.0.0.2')
            finally:
                browser_shell.stop(state)
