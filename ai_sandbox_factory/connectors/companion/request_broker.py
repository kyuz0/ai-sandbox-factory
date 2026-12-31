"""Request-only public socket and namespace-private host control; no execution."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
from datetime import datetime, timezone

if __package__:
    from ...containers.dev.shared import request_contract as contract
    from .request_store import Store
else:
    import request_contract as contract
    from request_store import Store

ADDRESS = '\0pi-factory-settings-request-control'
READ_SECONDS = 60  # Same frame deadline as the existing Factory HTTP controls.


class Receiver:
    def __init__(self, store):
        self.store = store
        self.changed = asyncio.Condition()
        self.revision = 0
        self.tasks = set()

    async def notify(self):
        async with self.changed:
            self.revision += 1
            self.changed.notify_all()

    def public(self, value):
        contract.exact(value, ('version', 'token', 'action', 'body'), label='Request frame')
        if type(value['version']) is not int or value['version'] != contract.VERSION:
            raise ValueError('Unsupported request protocol version. Ask the user to update this sandbox in Factory.')
        instance = self.store.authenticate(value['token'])
        action, body = value['action'], value['body']
        if action == 'schema':
            contract.exact(body, (), label='Schema')
            capabilities = self.store.capabilities(instance)
            return {'version': contract.VERSION, 'capabilities': capabilities, 'schema': contract.schema(capabilities)}
        if action == 'submit':
            return self.store.submit(instance, body)
        if action == 'status':
            contract.exact(body, (), ('id',), label='Status')
            if 'id' in body:
                contract.identifier(body['id'])
            return self.store.public(self.store.get(instance, body.get('id')))
        if action == 'cancel':
            contract.exact(body, ('id',), label='Cancel')
            return self.store.decide(instance, body['id'], 'cancelled')
        raise ValueError('The sandbox request socket supports schema, submit, status and cancel.')

    def control(self, value):
        contract.exact(value, ('operation',), ('instance', 'instances', 'token_hash', 'capabilities', 'id', 'hash', 'job', 'state', 'message'),
                       label='Host control')
        operation = value['operation']
        if operation == 'register':
            contract.exact(value, ('operation', 'instance', 'token_hash', 'capabilities'), label='Register')
            return self.store.register(value['instance'], value['token_hash'], value['capabilities'])
        if operation == 'revoke':
            contract.exact(value, ('operation', 'instance'), label='Revoke')
            return self.store.revoke(value['instance'])
        if operation == 'disable':
            contract.exact(value, ('operation', 'instance'), label='Disable')
            return self.store.disable(value['instance'])
        if operation == 'reconcile':
            contract.exact(value, ('operation', 'instances'), label='Reconcile namespaces')
            return self.store.reconcile(value['instances'])
        if operation == 'get':
            contract.exact(value, ('operation', 'instance'), ('id',), label='Get request')
            return self.store.get(value['instance'], value.get('id'))
        if operation == 'history':
            contract.exact(value, ('operation', 'instances'), label='Request history')
            instances = value['instances']
            if not isinstance(instances, list) or not 1 <= len(instances) <= 32:
                raise ValueError('Choose between one and 32 request histories.')
            result = {}
            for key in map(contract.identifier, instances):
                try:
                    result[key] = self.store.history(key)
                except (ValueError, KeyError, TypeError):
                    result[key] = None
            return result
        if operation == 'list':
            contract.exact(value, ('operation',), label='List requests')
            return self.store.summaries()
        if operation == 'claim':
            contract.exact(value, ('operation', 'instance', 'id', 'hash', 'job'), label='Claim')
            return self.store.claim(value['instance'], value['id'], value['hash'], value['job'])
        if operation == 'reject':
            contract.exact(value, ('operation', 'instance', 'id'), label='Reject')
            return self.store.decide(value['instance'], value['id'], 'rejected')
        if operation == 'settle':
            contract.exact(value, ('operation', 'instance', 'id', 'job', 'state'), ('message',), label='Settle')
            return self.store.settle(value['instance'], value['id'], value['job'], value['state'], value.get('message', ''))
        raise ValueError('Choose register, disable, revoke, get, list, history, claim, reject or settle on host control.')

    async def watch(self, value, writer):
        contract.exact(value, ('operation',), label='Watch')
        revision = -1
        while True:
            async with self.changed:
                await self.changed.wait_for(lambda: self.revision != revision)
                revision = self.revision
            # Host snapshots cover the user's enrolled sandboxes; the public
            # request-frame budget does not impose a sandbox-count limit here.
            writer.write((json.dumps({'ok': True, 'revision': revision, 'result': self.store.summaries()},
                                     ensure_ascii=True, separators=(',', ':')) + '\n').encode())
            # A stalled watcher cannot hold the control accept loop or a store
            # transaction. Changes coalesce while this writer drains.
            await asyncio.wait_for(writer.drain(), READ_SECONDS)

    async def handle(self, reader, writer, *, private=False):
        task = asyncio.current_task()
        self.tasks.add(task)
        request_id = secrets.token_hex(16)
        stage = 'read-frame'
        try:
            # Let ready control/peer tasks run before decoding another frame.
            await asyncio.sleep(0)
            data = await asyncio.wait_for(reader.readuntil(b'\n'), READ_SECONDS)
            if len(data) > contract.FRAME_BYTES:
                raise ValueError(f'Request exceeds the {contract.FRAME_BYTES}-byte JSON frame.')
            value = contract.loads(data)
            if private and value.get('operation') == 'watch':
                stage = 'watch'
                watching = asyncio.create_task(self.watch(value, writer))
                disconnect = asyncio.create_task(reader.read(1))
                try:
                    done, _ = await asyncio.wait((watching, disconnect), return_when=asyncio.FIRST_COMPLETED)
                    if watching in done:
                        await watching
                finally:
                    watching.cancel()
                    disconnect.cancel()
                    await asyncio.gather(watching, disconnect, return_exceptions=True)
                return
            stage = 'dispatch'
            before = self.store.database.total_changes
            result = self.control(value) if private else self.public(value)
            if self.store.database.total_changes != before:
                await self.notify()
            response = {'ok': True, 'result': result}
            # Private summaries may cover arbitrarily many host-enrolled
            # sandboxes. This channel never enters the workspace namespace.
            output = ((json.dumps(response, ensure_ascii=True, separators=(',', ':')) + '\n').encode()
                      if private else contract.frame(response))
            writer.write(output)
            stage = 'write-response'
            await asyncio.wait_for(writer.drain(), READ_SECONDS)
        except asyncio.CancelledError:
            writer.transport.abort()
            raise
        except (ValueError, TypeError, OSError, sqlite3.Error, asyncio.TimeoutError,
                asyncio.IncompleteReadError, asyncio.LimitOverrunError) as error:
            detail = str(error) or 'The request connection closed or exceeded its frame deadline.'
            if isinstance(error, asyncio.LimitOverrunError):
                detail = f'Cannot read settings request: the JSON frame exceeds {contract.FRAME_BYTES} bytes. Submit a smaller request.'
            elif isinstance(error, asyncio.TimeoutError):
                detail = f'Settings-request {stage} timed out after {READ_SECONDS} seconds. Check request status before submitting again.'
            if isinstance(error, sqlite3.Error):
                detail = f'Cannot save or read settings requests: {detail}. Ask the user to check the request volume and free space in Factory.'
            print(json.dumps({'time': datetime.now(timezone.utc).isoformat(), 'request_id': request_id,
                              'channel': 'private-control' if private else 'public-request', 'stage': stage, 'error': detail}), flush=True)
            try:
                writer.write(contract.frame({'ok': False, 'error': detail, 'request_id': request_id}))
                await asyncio.wait_for(writer.drain(), READ_SECONDS)
            except (ValueError, OSError, asyncio.TimeoutError):
                writer.transport.abort()  # Never wait for a stalled error reader.
        finally:
            self.tasks.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def close(self):
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve(path='/socket/api.sock', private='/private/requests.sqlite', address=ADDRESS):
    store = Store(private)
    receiver = Receiver(store)
    servers = []
    try:
        Path(path).unlink(missing_ok=True)
        public = await asyncio.start_unix_server(receiver.handle, path=path, limit=contract.FRAME_BYTES)
        servers.append(public)
        os.chmod(path, 0o666)
        control = await asyncio.start_unix_server(lambda r, w: receiver.handle(r, w, private=True),
                                                 path=address, limit=contract.FRAME_BYTES)
        servers.append(control)
        async with public, control:
            await asyncio.gather(public.serve_forever(), control.serve_forever())
    finally:
        for server in servers:
            server.close()
            await server.wait_closed()
        await receiver.close()
        store.close()


if __name__ == '__main__':
    # SQLite FULL WAL commits preserve completed slot transitions on shutdown.
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    asyncio.run(serve())
