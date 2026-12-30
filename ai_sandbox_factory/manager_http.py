"""Authenticated loopback HTTP adapter for the native Factory manager."""
from contextlib import asynccontextmanager
from contextlib import suppress
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import subprocess
import time
import weakref
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from .manager_application import Application
from .network_activity import ActivityCollector, HEARTBEAT_SECONDS, OUTCOMES, SOURCES

ASSETS = Path(__file__).with_name('manager_assets')


def build_identity():
    digest = hashlib.sha256()
    paths = [*sorted(ASSETS.rglob('*')), *sorted(Path(__file__).parent.glob('*.py'))]
    for path in paths:
        if path.is_file():
            digest.update(path.name.encode() + b'\0' + path.read_bytes())
    return digest.hexdigest()


class HTTP:
    def __init__(self, root, origin, *, application=None):
        self.application = application or Application(root)
        self.origin = origin
        self.host = urlsplit(origin).netloc
        self.build = build_identity()
        self.sessions = set()
        self.pairs = {}
        self.inventory_guard = asyncio.Lock()
        self.inventory_task = None
        self.inventory_polling = False
        self.update_guard = asyncio.Lock()
        self.update_task = None
        self.update_checked = 0
        self.catalogue_tasks = set()
        self.diagnostic_tasks = set()
        self.log_tasks = set()
        self.log_guards = weakref.WeakValueDictionary()
        self.stopping_reads = False
        self.activity = ActivityCollector(self.application)

    def pair(self):
        now = time.monotonic()
        self.pairs = {key: expiry for key, expiry in self.pairs.items() if expiry > now}
        code = secrets.token_urlsafe(32)
        self.pairs[code] = now + 120
        return self.origin + '/#pair=' + code

    def authenticate(self, request):
        authority = request.headers.get('authorization', '')
        return next((token for token in self.sessions if hmac.compare_digest(authority.encode(), ('Bearer ' + token).encode())), None)

    def guard(self, request):
        if request.headers.get('host') != self.host:
            raise PermissionError('This Host is not the Factory manager address. Open its current local link.')
        origin = request.headers.get('origin')
        if origin is not None and origin != self.origin:
            raise PermissionError('This browser origin cannot access the Factory manager. Open its own local page.')
        if request.method != 'GET' and origin != self.origin:
            raise PermissionError('A manager action requires its exact browser Origin. Reopen the local page.')

    async def body(self, request):
        if request.headers.get('content-type', '').split(';')[0] != 'application/json':
            raise ValueError('Manager actions require a JSON request. Reload the application.')
        # This bound is only for small control messages, never inference/uploads.
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 2 * 1024 * 1024:
                raise ValueError('This settings message exceeds 2 MiB. Shorten the submitted form before retrying.')
        try:
            value = json.loads(data)
        except (ValueError, UnicodeDecodeError) as error:
            raise ValueError('The manager request is not valid JSON. Reload the application before retrying.') from error
        if not isinstance(value, dict):
            raise ValueError('The manager request must be a JSON object.')
        return value

    async def inventory(self, *, polling=False):
        async with self.inventory_guard:
            if self.inventory_polling and not polling and not self.inventory_task.done():
                # A background poll reuses the previous setup result. Finish it
                # before serving Check again so the two inventories cannot race.
                await asyncio.shield(self.inventory_task)
            if self.inventory_task is None or self.inventory_task.done():
                self.inventory_polling = polling
                kwargs = {'polling': True} if polling else {}
                self.inventory_task = asyncio.create_task(asyncio.to_thread(self.application.inventory, **kwargs))
            task = self.inventory_task
        return await asyncio.shield(task)

    async def application_update(self):
        from . import updates
        def check():
            installed = updates.installed_version()
            return {'installed': installed, 'available': updates.available_update(installed),
                    'command': list(updates.UPGRADE_COMMAND), 'pipx': updates.pipx_install()}
        async with self.update_guard:
            failed = self.update_task is not None and self.update_task.done() and (
                self.update_task.cancelled() or self.update_task.exception() is not None)
            if self.update_task is None or failed or (self.update_task.done() and time.monotonic() - self.update_checked >= 900):
                self.update_task = asyncio.create_task(asyncio.to_thread(check))
                self.update_checked = time.monotonic()
            task = self.update_task
        return await asyncio.shield(task)

    async def speech_catalogue(self, body):
        return await self.metadata_catalogue(self.application.speech_models, body)

    async def diagnostic_read(self, loader, *args):
        task = asyncio.create_task(asyncio.to_thread(loader, *args))
        self.diagnostic_tasks.add(task)
        def completed(done):
            self.diagnostic_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(completed)
        return await asyncio.shield(task)

    async def container_logs(self, request, name, body, *, mcp=False):
        label = 'MCP connection read' if mcp else 'log read'
        if self.stopping_reads:
            raise ValueError(f'The manager is stopping. Reopen it before starting another {label}.')
        guard = self.log_guards.setdefault(name, asyncio.Lock())
        async def read():
            async with guard:
                if mcp:
                    return await self.application.mcp_connections(name, body)
                return await self.application.container_logs(name, body)
        task = asyncio.create_task(read())
        self.log_tasks.add(task)
        def completed(done):
            self.log_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(completed)
        async def disconnected():
            while True:
                if (await request.receive())['type'] == 'http.disconnect':
                    return
        watcher = asyncio.create_task(disconnected())
        try:
            done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                return {'cancelled': True}
            return task.result()
        except asyncio.CancelledError:
            if self.stopping_reads:
                raise ValueError(f'The manager stopped this {label}. Reopen it before reading again.') from None
            raise
        finally:
            if not task.done():
                task.cancel()
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue

    @staticmethod
    def _security_headers():
        return {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                'Cross-Origin-Opener-Policy': 'same-origin',
                'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src data:; connect-src 'self'; font-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"}

    @staticmethod
    def _activity_filters(params):
        def clean_int(key, default, minimum, maximum):
            raw = params.get(key)
            if raw is None or raw == '':
                return default
            try:
                value = int(raw)
            except ValueError as error:
                raise ValueError(f'Activity parameter {key!r} must be a whole number.') from error
            return max(minimum, min(maximum, value))
        source = (params.get('source') or '').strip()
        if source and source not in SOURCES:
            raise ValueError('Choose a listed activity source filter.')
        outcome = (params.get('outcome') or '').strip()
        if outcome and outcome not in OUTCOMES:
            raise ValueError('Choose a listed activity outcome filter.')
        return {
            'after': clean_int('after', 0, 0, 10**12),
            'limit': clean_int('limit', 500, 1, 2000),
            'sandbox_name': (params.get('sandbox') or '').strip(),
            'source': source,
            'outcome': outcome,
            'query': (params.get('q') or '').strip()[:200],
        }

    def activity_stream(self, request: Request):
        filters = self._activity_filters(request.query_params)
        queue = self.activity.subscribe()

        async def events():
            try:
                snapshot = self.activity.snapshot(**filters)
                yield f'event: snapshot\ndata: {json.dumps(snapshot, ensure_ascii=True)}\n\n'
                last_meta = (snapshot['sandboxes'], snapshot['unrestricted'], snapshot['errors'], snapshot['active_streams'])
                while not self.stopping_reads:
                    if await request.is_disconnected():
                        return
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        current = self.activity.snapshot(after=self.activity.seq, limit=1)
                        meta = (current['sandboxes'], current['unrestricted'], current['errors'], current['active_streams'])
                        if meta != last_meta:
                            last_meta = meta
                            status_payload = {
                                'sandboxes': current['sandboxes'],
                                'unrestricted': current['unrestricted'],
                                'errors': current['errors'],
                                'active_streams': current['active_streams'],
                                'seq': current['seq'],
                            }
                            yield f'event: status\ndata: {json.dumps(status_payload, ensure_ascii=True)}\n\n'
                        else:
                            yield ': heartbeat\n\n'
                        continue
                    if filters['sandbox_name'] and item['sandbox'] != filters['sandbox_name']:
                        continue
                    if filters['source'] and item['source'] != filters['source']:
                        continue
                    if filters['outcome'] and item['outcome'] != filters['outcome']:
                        continue
                    if filters['query']:
                        needle = filters['query'].casefold()
                        haystack = ' '.join((
                            item['sandbox'], item['agent'], item['source'], item['outcome'],
                            item['method'], item['destination'], str(item['status'] or ''),
                            item['request_id'], item['detail'],
                        )).casefold()
                        if needle not in haystack:
                            continue
                    yield f'event: activity\ndata: {json.dumps(item, ensure_ascii=True)}\n\n'
            except asyncio.CancelledError:
                return
            finally:
                self.activity.unsubscribe(queue)

        headers = {**self._security_headers(), 'X-Accel-Buffering': 'no'}
        return StreamingResponse(events(), media_type='text/event-stream', headers=headers)

    def stop_reads(self):
        self.stopping_reads = True
        for task in tuple(self.log_tasks):
            task.cancel()

    async def metadata_catalogue(self, loader, *args):
        # Changing a source may leave its previous public metadata read in
        # flight. Keep those reads owned through disconnect and bound their
        # concurrent host work without blocking a newer source behind one URL.
        if len(self.catalogue_tasks) >= 4:
            raise ValueError('Four model discovery requests are still running. Wait for one to finish, or enter the model ID directly; your saved settings are kept.')
        task = asyncio.create_task(asyncio.to_thread(loader, *args))
        self.catalogue_tasks.add(task)
        def completed(done):
            self.catalogue_tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(completed)
        return await asyncio.shield(task)

    async def route(self, request: Request):
        response = None
        try:
            self.guard(request)
            path = request.url.path
            if request.method == 'GET' and (path == '/' or path.startswith('/assets/')):
                relative = 'index.html' if path == '/' else path.removeprefix('/')
                asset = (ASSETS / relative).resolve()
                if not asset.is_relative_to(ASSETS.resolve()) or not asset.is_file():
                    return JSONResponse({'error': 'The requested application asset does not exist. Reopen the current manager.'}, status_code=404)
                response = FileResponse(asset)
            else:
                body = await self.body(request) if request.method == 'POST' else {}
                if path == '/api/pair' and request.method == 'POST':
                    code = body.get('code')
                    if set(body) != {'code'} or not isinstance(code, str) or self.pairs.pop(code, 0) <= time.monotonic():
                        raise PermissionError('This pairing link expired or was already used.')
                    session = secrets.token_urlsafe(32)
                    self.sessions.add(session)
                    value = {'token': session, 'root': self.application.store.identity, 'build': self.build}
                else:
                    session = self.authenticate(request)
                    if session is None:
                        raise PermissionError('This browser is not paired with Factory. Open a fresh link from the terminal manager.')
                    client_build = request.headers.get('x-factory-build')
                    if client_build and client_build != self.build:
                        raise ValueError('This page belongs to another Factory build. Reload and pair again; your saved drafts remain available.')
                    parts = path.strip('/').split('/')
                    if request.method == 'GET' and path == '/api/inventory':
                        value = await self.inventory(polling=request.query_params.get('poll') == '1')
                    elif request.method == 'GET' and path == '/api/activity':
                        self.activity.ensure_started()
                        value = self.activity.snapshot(**self._activity_filters(request.query_params))
                    elif request.method == 'GET' and path == '/api/activity/stream':
                        return self.activity_stream(request)
                    elif request.method == 'GET' and path == '/api/application-update':
                        value = await self.application_update()
                    elif request.method == 'POST' and path == '/api/folders/list':
                        value = await asyncio.to_thread(self.application.folders, body)
                    elif request.method == 'GET' and path == '/api/defaults':
                        value = await asyncio.to_thread(self.application.defaults_metadata)
                    elif request.method == 'POST' and path == '/api/defaults/draft':
                        value = await asyncio.to_thread(self.application.defaults_draft, body)
                    elif request.method == 'POST' and path == '/api/defaults/review':
                        value = await asyncio.to_thread(self.application.defaults_review, body, session)
                    elif request.method == 'POST' and path == '/api/defaults/apply':
                        value = await asyncio.to_thread(self.application.defaults_apply, body, session)
                    elif request.method == 'POST' and path == '/api/library/schedule':
                        from . import library_updates
                        if not isinstance(body, dict) or set(body) != {'hours'}:
                            raise ValueError('Provide only the Library check interval in hours.')
                        await asyncio.to_thread(library_updates.set_interval, body['hours'])
                        value = {'hours': body['hours']}
                    elif request.method == 'POST' and path == '/api/library/check':
                        from . import library_updates, registry
                        if body:
                            raise ValueError('Check registered Library sources without additional options.')
                        library_updates.start(registry.root().resolve(), True)
                        value = {'checking': True}
                    elif request.method == 'GET' and path == '/api/library':
                        value = await asyncio.to_thread(self.application.library)
                    elif request.method == 'GET' and path == '/api/library/aws':
                        value = await asyncio.to_thread(self.application.aws_library)
                    elif request.method == 'GET' and path == '/api/library/skills':
                        value = await asyncio.to_thread(self.application.skill_library)
                    elif request.method == 'GET' and len(parts) == 5 and parts[:4] == ['api', 'library', 'skills', 'discoveries']:
                        value = await asyncio.to_thread(self.application.skill_discovery, parts[4])
                    elif request.method == 'POST' and path == '/api/library/draft':
                        value = await asyncio.to_thread(self.application.library_draft, body)
                    elif request.method == 'POST' and path == '/api/library/review':
                        value = await asyncio.to_thread(self.application.library_review, body, session)
                    elif request.method == 'POST' and path == '/api/library/apply':
                        value = await asyncio.to_thread(self.application.library_apply, body, session)
                    elif request.method == 'POST' and path in ('/api/voice/output', '/api/voice/preview'):
                        from . import voice_output
                        loader = voice_output.preview if path.endswith('/preview') else voice_output.discover
                        value = await self.metadata_catalogue(loader, body)
                    elif request.method == 'POST' and path == '/api/voice/catalogue':
                        value = await self.speech_catalogue(body)
                    elif request.method == 'POST' and path == '/api/images/catalogue':
                        from . import image_generation
                        value = await self.metadata_catalogue(image_generation.discover, body)
                    elif request.method == 'GET' and path == '/api/creation':
                        value = await asyncio.to_thread(self.application.creation_metadata)
                    elif request.method == 'POST' and path == '/api/creation/models':
                        value = await asyncio.to_thread(self.application.creation_models, body)
                    elif request.method == 'POST' and path == '/api/creation/sites':
                        value = await asyncio.to_thread(self.application.creation_sites, body)
                    elif request.method == 'POST' and path == '/api/creation/workspace':
                        value = await asyncio.to_thread(self.application.creation_workspace, body)
                    elif request.method == 'POST' and path == '/api/creation/import':
                        value = await asyncio.to_thread(self.application.creation_import, body)
                    elif request.method == 'POST' and path == '/api/creation/template':
                        value = await asyncio.to_thread(self.application.creation_template, body)
                    elif request.method == 'POST' and path == '/api/creation/follow-up':
                        value = await asyncio.to_thread(self.application.creation_followup, body)
                    elif request.method == 'POST' and path == '/api/creation/cleanup-review':
                        value = await asyncio.to_thread(self.application.creation_cleanup_review, body, session)
                    elif request.method == 'POST' and path == '/api/creation/cleanup-apply':
                        value = await asyncio.to_thread(self.application.creation_cleanup_apply, body, session)
                    elif request.method == 'GET' and len(parts) == 4 and parts[:3] == ['api', 'creation', 'cleanup-reviews']:
                        value = await asyncio.to_thread(self.application.cleanup_review_metadata, parts[3])
                    elif request.method == 'POST' and path == '/api/creation/choices':
                        value = await asyncio.to_thread(self.application.creation_choices, body)
                    elif request.method == 'POST' and path == '/api/creation/draft':
                        value = await asyncio.to_thread(self.application.creation_draft, body)
                    elif request.method == 'POST' and path == '/api/creation/review':
                        value = await asyncio.to_thread(self.application.creation_review, body, session)
                    elif request.method == 'POST' and path == '/api/creation/apply':
                        value = await asyncio.to_thread(self.application.creation_apply, body, session)
                    elif request.method == 'GET' and path == '/api/jobs':
                        value = {'jobs': await asyncio.to_thread(self.application.jobs)}
                    elif request.method == 'GET' and len(parts) == 3 and parts[:2] == ['api', 'jobs']:
                        value = await asyncio.to_thread(self.application.job, parts[2])
                    elif request.method == 'POST' and len(parts) == 4 and parts[:2] == ['api', 'jobs'] and parts[3] == 'editor-link':
                        if body:
                            raise ValueError('Open editor uses only its completed job ID; extra connection choices are not accepted.')
                        value = await asyncio.to_thread(self.application.editor_link, parts[2])
                    elif request.method == 'POST' and len(parts) == 4 and parts[:2] == ['api', 'jobs'] and parts[3] == 'cancel':
                        if body:
                            raise ValueError('Cancel the exact creation job by its ID; extra operation choices are not accepted.')
                        value = await asyncio.to_thread(self.application.cancel_creation, parts[2])
                    elif request.method == 'POST' and len(parts) == 4 and parts[:2] == ['api', 'jobs'] and parts[3] == 'cancel-packages':
                        if body:
                            raise ValueError('Cancel the exact package job by its ID without additional fields.')
                        value = await asyncio.to_thread(self.application.cancel_packages, parts[2])
                    elif request.method == 'GET' and len(parts) == 3 and parts[:2] == ['api', 'drafts']:
                        value = await asyncio.to_thread(self.application.draft, parts[2])
                    elif request.method == 'POST' and len(parts) == 4 and parts[:2] == ['api', 'drafts'] and parts[3] == 'discard':
                        if set(body) != {'revision'}:
                            raise ValueError('Discard requires the exact saved draft revision.')
                        await asyncio.to_thread(self.application.discard_draft, parts[2], body['revision'])
                        value = {'discarded': True}
                    elif request.method == 'POST' and len(parts) == 5 and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'chat-copy':
                        value = await asyncio.to_thread(self.application.chat_copy, parts[2], parts[4], body, session)
                    elif request.method == 'POST' and len(parts) == 5 and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'transfers':
                        name, operation = parts[2], parts[4]
                        if operation == 'metadata':
                            value = await asyncio.to_thread(self.application.transfer_metadata, name, body)
                        elif operation == 'draft':
                            value = await asyncio.to_thread(self.application.transfer_draft, name, body)
                        elif operation == 'review':
                            value = await asyncio.to_thread(self.application.transfer_review, name, body, session)
                        elif operation == 'apply':
                            value = await asyncio.to_thread(self.application.transfer_apply, name, body, session)
                        else:
                            raise ValueError('Choose a listed transfer operation.')
                    elif len(parts) in (4, 5) and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'service-setup':
                        name = parts[2]
                        if request.method == 'GET' and len(parts) == 4:
                            value = await asyncio.to_thread(self.application.service_setup_metadata, name)
                        elif request.method == 'POST' and len(parts) == 5:
                            handlers = {'status': self.application.service_setup_status,
                                        'handoff': self.application.service_setup_handoff,
                                        'draft': self.application.service_setup_draft,
                                        'review': self.application.service_setup_review,
                                        'apply': self.application.service_setup_apply}
                            if parts[4] not in handlers:
                                raise ValueError('Choose a displayed service setup action.')
                            args = (name, body, session) if parts[4] in ('review', 'apply') else (name, body)
                            value = await asyncio.to_thread(handlers[parts[4]], *args)
                        else:
                            raise ValueError('Choose a displayed service setup action.')
                    elif len(parts) in (4, 5) and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'connections':
                        name = parts[2]
                        if request.method == 'GET' and len(parts) == 4:
                            value = await asyncio.to_thread(self.application.connection_metadata, name)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'keys':
                            value = await asyncio.to_thread(self.application.connection_keys, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'draft':
                            value = await asyncio.to_thread(self.application.connection_draft, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'review':
                            value = await asyncio.to_thread(self.application.connection_review, name, body, session)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'apply':
                            value = await asyncio.to_thread(self.application.connection_apply, name, body, session)
                        else:
                            raise ValueError('Choose the listed connection form, saved-key choices, review or Apply operation.')
                    elif len(parts) in (4, 5) and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'provider-keys':
                        name = parts[2]
                        if request.method == 'GET' and len(parts) == 4:
                            value = await asyncio.to_thread(self.application.provider_key_metadata, name)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'keys':
                            value = await asyncio.to_thread(self.application.provider_key_choices, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'draft':
                            value = await asyncio.to_thread(self.application.provider_key_draft, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'review':
                            value = await asyncio.to_thread(self.application.provider_key_review, name, body, session)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'forget-review':
                            value = await asyncio.to_thread(self.application.provider_key_forget_review, name, body, session)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'apply':
                            value = await asyncio.to_thread(self.application.provider_key_apply, name, body, session)
                        else:
                            raise ValueError('Choose the listed provider-key form, saved keys, review, Forget review or Apply operation.')
                    elif len(parts) in (4, 5) and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'models':
                        name = parts[2]
                        if request.method == 'GET' and len(parts) == 4:
                            value = await asyncio.to_thread(self.application.model_metadata, name)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'catalogue':
                            value = await asyncio.to_thread(self.application.model_catalogue, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'draft':
                            value = await asyncio.to_thread(self.application.model_draft, name, body)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'review':
                            value = await asyncio.to_thread(self.application.model_review, name, body, session)
                        elif request.method == 'POST' and len(parts) == 5 and parts[4] == 'apply':
                            value = await asyncio.to_thread(self.application.model_apply, name, body, session)
                        else:
                            raise ValueError('Choose a listed model catalogue, draft, review or Apply operation.')
                    elif request.method == 'GET' and len(parts) == 5 and parts[:2] == ['api', 'sandboxes'] and parts[3] == 'requests':
                        value = await asyncio.to_thread(self.application.request_status, parts[2], parts[4])
                    elif len(parts) == 4 and parts[:2] == ['api', 'sandboxes']:
                        name, action = parts[2:]
                        if request.method == 'GET' and action == 'diagnostics':
                            value = await self.diagnostic_read(self.application.diagnostics, name)
                        elif request.method == 'POST' and action == 'diagnose':
                            value = await self.diagnostic_read(self.application.diagnose, name, body)
                        elif request.method == 'POST' and action == 'maintenance':
                            value = await self.diagnostic_read(self.application.maintenance, name, body)
                        elif request.method == 'POST' and action == 'terminal-handoff':
                            value = await asyncio.to_thread(self.application.terminal_handoff, name, body)
                        elif request.method == 'POST' and action == 'maintenance-status':
                            value = await self.diagnostic_read(self.application.maintenance_status, name, body)
                        elif request.method == 'POST' and action == 'mcp-list':
                            value = await self.container_logs(request, name, body, mcp=True)
                        elif request.method == 'POST' and action == 'logs':
                            value = await self.container_logs(request, name, body)
                        elif request.method == 'POST' and action == 'embedding-catalogue':
                            value = await self.metadata_catalogue(self.application.embedding_catalogue, name, body)
                        elif request.method == 'GET' and action == 'settings':
                            value = await asyncio.to_thread(self.application.settings, name)
                        elif request.method == 'POST' and action == 'draft':
                            value = await asyncio.to_thread(self.application.save_draft, name, body)
                        elif request.method == 'POST' and action == 'request-review':
                            value = await asyncio.to_thread(self.application.request_review, name, body, session)
                        elif request.method == 'POST' and action == 'package-drafts':
                            value = await asyncio.to_thread(self.application.package_drafts, name, body)
                        elif request.method == 'POST' and action == 'saved-service-data':
                            value = await asyncio.to_thread(self.application.saved_service_data, name, body)
                        elif request.method == 'POST' and action == 'service-data-draft':
                            value = await asyncio.to_thread(self.application.save_service_data_draft, name, body)
                        elif request.method == 'POST' and action == 'package-draft':
                            value = await asyncio.to_thread(self.application.save_package_draft, name, body)
                        elif request.method == 'POST' and action == 'cli-recipe':
                            value = await self.diagnostic_read(self.application.cli_recipe, name, body)
                        elif request.method == 'POST' and action == 'lifecycle-review':
                            value = await asyncio.to_thread(self.application.lifecycle_review, name, body, session)
                        elif request.method == 'POST' and action == 'incomplete-cleanup-review':
                            value = await asyncio.to_thread(self.application.incomplete_cleanup_review, name, body, session)
                        elif request.method == 'POST' and action == 'incomplete-cleanup-apply':
                            value = await asyncio.to_thread(self.application.incomplete_cleanup_apply, name, body, session)
                        elif request.method == 'POST' and action == 'lifecycle-apply':
                            value = await asyncio.to_thread(self.application.lifecycle_apply, name, body, session)
                        elif request.method == 'POST' and action == 'request-decision':
                            value = await asyncio.to_thread(self.application.request_decide, name, body, session)
                        elif request.method == 'POST' and action == 'apply':
                            value = await asyncio.to_thread(self.application.apply, name, body, session)
                        elif request.method == 'POST' and action == 'preview':
                            value = await asyncio.to_thread(self.application.preview, name, body, session)
                        else:
                            raise ValueError(f'Unknown sandbox action {action!r}. No operation was started.')
                    elif request.method == 'POST' and path == '/api/logout':
                        self.sessions.discard(session)
                        value = {'signed_out': True}
                    else:
                        return JSONResponse({'error': 'Unknown manager route.'}, status_code=404)
                response = JSONResponse(value)
        except PermissionError as error:
            response = JSONResponse({'error': str(error)}, status_code=403)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if isinstance(error, subprocess.CalledProcessError):
                detail = f'Factory operation exited with status {error.returncode}: {error.stderr or error.stdout or error}'
            else:
                detail = str(error)
            from .manager_jobs import ReviewRefused
            from .operation_locks import LockBusy
            response = JSONResponse({'error': detail, **({'admission': 'not-admitted'} if isinstance(error, ReviewRefused) else {}),
                                     **({'busy': True} if isinstance(error, LockBusy) else {})},
                                    status_code=409 if isinstance(error, ValueError) else 503)
        response.headers.update(self._security_headers())
        return response

    def app(self):
        @asynccontextmanager
        async def lifespan(app):
            try:
                yield
            finally:
                self.stop_reads()
                await self.activity.close()
                if self.inventory_task:
                    await asyncio.gather(self.inventory_task, return_exceptions=True)
                if self.update_task:
                    await asyncio.gather(self.update_task, return_exceptions=True)
                if self.catalogue_tasks:
                    await asyncio.gather(*self.catalogue_tasks, return_exceptions=True)
                if self.diagnostic_tasks:
                    await asyncio.gather(*self.diagnostic_tasks, return_exceptions=True)
                if self.log_tasks:
                    await asyncio.gather(*self.log_tasks, return_exceptions=True)
                await asyncio.to_thread(self.application.close)
        return Starlette(routes=[Route('/{path:path}', self.route, methods=['GET', 'POST'])], lifespan=lifespan)
