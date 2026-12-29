"""Microsandbox's private SSH streams and fixed scratch-to-workspace services.

This process never accepts a machine name, user, command or target from a
sandbox. Only the host has the separate control socket.
"""
import asyncio
from contextlib import suppress
from functools import partial
import json
import os
from pathlib import Path
import socket
import sys

from . import scratch_policy


def request(directory, action, ports=()):
    with socket.socket(socket.AF_UNIX) as control:
        control.settimeout(8)
        try:
            control.connect(str(directory / 'control'))
        except (ConnectionRefusedError, FileNotFoundError):
            return None
        control.sendall(json.dumps([action, list(ports)]).encode() + b'\n')
        message = control.makefile('rb').readline(2048)
    if not message:
        raise ValueError('The scratch VM relay stopped before acknowledging the change.')
    value = json.loads(message)
    if 'error' in value:
        raise ValueError(value['error'])
    return value


async def _pump(source, sink):
    while chunk := await source.read(65536):
        sink.write(chunk)
        await sink.drain()
    if sink.can_write_eof():
        sink.write_eof()


async def _stream(reader, writer, command, env, clients):
    task = asyncio.current_task()
    process = None
    clients.add(task)
    try:
        if len(clients) > 32:
            return
        process = await asyncio.create_subprocess_exec(*command, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        upload = asyncio.create_task(_pump(reader, process.stdin))
        try:
            await _pump(process.stdout, writer)
        finally:
            upload.cancel()
            await asyncio.gather(upload, return_exceptions=True)
    except (OSError, ConnectionError):
        pass
    finally:
        writer.close()
        if process and process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            await process.wait()
        clients.discard(task)


async def _disconnect(listeners, clients):
    # wait_closed() also waits for connected clients on Python 3.12+.
    for listener in listeners:
        listener.close()
    active = tuple(clients)
    for task in active:
        task.cancel()
    await asyncio.gather(*active, return_exceptions=True)
    for listener in listeners:
        await listener.wait_closed()


async def serve(state, generation, workspace):
    from . import sandbox
    from .scratch_linux import Machine
    vm = Machine(state, generation)
    config = json.loads((state / 'config.json').read_text())
    sessions, connections, listeners = set(), set(), []
    approved_ports = []
    stopping = asyncio.Event()
    lock = asyncio.Lock()
    os.umask(0o077)
    os.chdir(state / 'scratch-client')  # Avoid the Unix socket absolute-path limit.
    Path('ssh.sock').unlink(missing_ok=True)
    ssh = await asyncio.start_unix_server(partial(_stream, command=vm.command(
        'ssh', 'serve', '--stdio', '--user', 'root', vm.name), env=vm.env, clients=sessions), 'ssh.sock')

    async def close_services():
        approved_ports.clear()
        await _disconnect(listeners, connections)
        listeners.clear()

    async def listen(path, target, port):
        path.unlink(missing_ok=True)
        cmd = [config['engine'], 'exec', '-i', target, 'socat', '-', f'TCP:127.0.0.1:{port}']
        listeners.append(await asyncio.start_unix_server(
            partial(_stream, command=cmd, env=None, clients=connections), str(path)))

    async def control(reader, writer):
        try:
            action, ports = json.loads(await asyncio.wait_for(reader.readline(), timeout=3))
            async with lock:
                if action == 'stop':
                    await _disconnect([ssh], sessions)
                    await close_services()
                    stopping.set()
                elif action in ('services', 'services-web'):
                    await close_services()
                    if action == 'services-web':
                        gateway = sandbox.inspect(config, sandbox.names(config)[1])
                        if not gateway or not gateway['State']['Running']:
                            raise ValueError('Start the sandbox gateway before enabling VM web access.')
                        await listen(vm.run / 'web/proxy.sock', gateway['Id'], scratch_policy.WEB_PORT)
                    for i, port in enumerate(scratch_policy.ports(ports)):
                        await listen(vm.run / f'app{i}', workspace, port)
                        approved_ports.append(port)
                elif action != 'status':
                    raise ValueError('Unknown scratch connection operation.')
                result = dict(workspace=workspace, sessions=len(sessions), ports=approved_ports,
                              internet=len(listeners) > len(approved_ports))
        except (OSError, ValueError, TimeoutError) as error:
            result = dict(error=str(error))
        writer.write(json.dumps(result).encode() + b'\n')
        await writer.drain()
        writer.close()

    path = vm.run / 'control'
    path.unlink(missing_ok=True)
    async with ssh, await asyncio.start_unix_server(control, str(path)):
        await stopping.wait()
    path.unlink(missing_ok=True)
    Path('ssh.sock').unlink(missing_ok=True)


if __name__ == '__main__':
    asyncio.run(serve(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
