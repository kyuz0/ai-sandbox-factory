"""Read-only browser projections of native sandbox troubleshooting operations."""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys

from . import container_logs, host_platform, manager_lifecycle, operations, profile_edit, registry, sandbox
from .manager_store import identifier


def metadata(application, name):
    with application.sandbox(name) as (state, generation, config):
        record = next((row for row in application.service.inventory(recover_requests=False)
                       if row['name'] == name), None)
        if record is None:
            raise ValueError('This sandbox is no longer listed. Refresh Sandboxes before opening troubleshooting.')
        containers = record.get('containers')
        profile = config.get('profile') or {}
        information, information_error = [], ''
        try:
            information = profile_edit.information(config, state)
        except (OSError, ValueError) as error:
            information_error = manager_lifecycle.diagnostic(str(error))
        guide, guide_error = '', ''
        try:
            selected = sandbox.selected_profile(config)
            if not selected.get('path'):
                raise ValueError('The saved profile has no source folder. Restore its profile snapshot to read its guide.')
            guide = registry.profile_guide(selected['path'])
        except (OSError, ValueError) as error:
            guide_error = manager_lifecycle.diagnostic(str(error))
        return {'name': name, 'instance': generation, 'engine': config.get('engine', ''),
                'containers': None if containers is None else [
                    {key: row[key] for key in ('role', 'name', 'status', 'purpose')} for row in containers],
                'inspection_error': manager_lifecycle.diagnostic(record.get('inspection_error') or record.get('error') or ''),
                'alerts': [alert._asdict() for alert in operations.sandbox_alerts(record)],
                'request_id': (record.get('settings_request') or {}).get('id', ''),
                'profile': {'name': profile.get('name', ''), 'description': profile.get('description', ''),
                            'information': information, 'information_error': information_error,
                            'guide': guide, 'guide_error': guide_error}}



def log_target(application, name, body):
    if set(body) != {'instance', 'container', 'tail'}:
        raise ValueError('Read logs for the listed sandbox instance, container and requested number of lines.')
    identifier(body['instance'])
    if not isinstance(body['container'], str) or not body['container']:
        raise ValueError('Choose a container from this sandbox’s container list.')
    if type(body['tail']) is not int or body['tail'] <= 0:
        raise ValueError('The number of log lines must be a positive whole number.')
    with application.sandbox(name, body['instance']) as (_, generation, config):
        manager_lifecycle.validate_config(config, name)
        host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
        owned = manager_lifecycle.containers(config)
        selected = next((row for row in owned if row[1] == body['container']), None)
        if selected is None:
            raise ValueError('This container is no longer owned by the selected sandbox. Refresh troubleshooting before reading its logs.')
        command = container_logs.command(config, selected[0], tail=body['tail'])
        return command, {'name': name, 'instance': generation, 'container': selected[1],
                         'container_id': selected[0], 'tail': body['tail']}


async def logs(application, name, body):
    # A fixed-purpose child owns both the engine lookup and the final read.
    # Cancellation during either phase therefore has one process group to reap.
    command = host_platform.python_command(__name__, '--root', str(application.store.root), '--name', name)
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True))
    process = None
    stderr = None
    complete = False
    try:
        process = await asyncio.shield(spawn)
        stderr = asyncio.create_task(window(process.stderr))
        process.stdin.write(json.dumps(body).encode())
        await process.stdin.drain()
        process.stdin.close()
        header = await process.stdout.readline()
        if not header:
            warning, _, _ = await asyncio.shield(stderr)
            code = await process.wait()
            complete = True
            raise ValueError(f'The container-log helper exited with status {code} before selecting a container. '
                             + manager_lifecycle.diagnostic(warning))
        try:
            target = json.loads(header)
        except (ValueError, UnicodeError):
            raise ValueError('The container-log helper did not return its target. '
                             + manager_lifecycle.diagnostic(header.decode(errors='replace'))) from None
        if not isinstance(target, dict):
            raise ValueError('The container-log helper returned an invalid target object.')
        if 'error' in target:
            warning, _, _ = await asyncio.shield(stderr)
            code = await process.wait()
            complete = True
            raise ValueError(f'{target["error"]} (exit {code})' + ('\n' + manager_lifecycle.diagnostic(warning) if warning else ''))
        if (set(target) != {'name', 'instance', 'container', 'container_id', 'tail'}
                or any(target.get(key) != value for key, value in
                       (('name', name), ('instance', body.get('instance')), ('container', body.get('container')), ('tail', body.get('tail'))))
                or not isinstance(target.get('container_id'), str) or not target['container_id']):
            raise ValueError('The container-log helper returned a different target. Refresh troubleshooting before retrying.')
        output, truncated, partial = await window(process.stdout)
        warning, warning_truncated, warning_partial = await asyncio.shield(stderr)
        code = await process.wait()
        complete = True
        return {**target, 'exit_status': code, 'output': manager_lifecycle.diagnostic(output),
                'lookup_output': manager_lifecycle.diagnostic(warning),
                'truncated': truncated, 'omitted_partial_line': partial,
                'lookup_truncated': warning_truncated or warning_partial,
                'display_bytes': manager_lifecycle.DIAGNOSTIC_BYTES}
    finally:
        await finish_read(spawn, process, stderr, complete)


async def finish_read(spawn, process, stderr, complete):
    # create_subprocess_exec may already have created its child when its
    # caller is cancelled. Keep the creation task until the handle exists.
    while not spawn.done():
        try:
            await asyncio.shield(spawn)
        except asyncio.CancelledError:
            continue
    if process is None and not spawn.cancelled():
        process = spawn.result()
    if process is not None and stderr is None:
        stderr = asyncio.create_task(window(process.stderr))
    if process is not None and not complete:
        cleanup = asyncio.create_task(reap(process))
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        await cleanup
    if stderr is not None:
        while not stderr.done():
            try:
                await asyncio.shield(stderr)
            except asyncio.CancelledError:
                continue
        stderr.result()


async def window(stream):
    output = bytearray()
    truncated = False
    limit = manager_lifecycle.DIAGNOSTIC_BYTES
    while chunk := await stream.read(8192):
        output.extend(chunk)
        if len(output) > limit:
            truncated = True
            del output[:max(0, len(output) - limit - 1)]
    partial = False
    if truncated:
        previous, output = output[0], output[1:]
        if previous != 10:
            end = output.find(b'\n')
            output = output[end + 1:] if end >= 0 else bytearray()
            partial = True
    return output.decode(errors='replace'), truncated, partial


async def reap(process):
    def kill(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
    async def drain():
        while await process.stdout.read(8192):
            pass
        await process.wait()
        while True:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            await asyncio.sleep(.05)
    kill(signal.SIGTERM)
    try:
        # Same reader shutdown allowance as the browser controller, within
        # the manager supervisor's stop deadline; no normal read timeout.
        await asyncio.wait_for(drain(), 5)
    except asyncio.TimeoutError:
        kill(signal.SIGKILL)
        try:
            await asyncio.wait_for(drain(), 5)
        except asyncio.TimeoutError:
            raise ValueError('The container-log reader did not stop its process group. Check the container engine before retrying.') from None
    if process.stdin is not None:
        process.stdin.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--name', required=True)
    args = parser.parse_args()
    from .manager_application import Application
    application = Application(args.root)
    try:
        command, target = log_target(application, args.name, json.load(sys.stdin))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        print(json.dumps({'error': 'Could not select the container for this log read. Check the diagnostic below and refresh troubleshooting.'}), flush=True)
        raise SystemExit(2) from None
    finally:
        application.close()
    print(json.dumps(target), flush=True)
    try:
        os.dup2(sys.stdout.fileno(), sys.stderr.fileno())
        os.execvp(command[0], command)
    except OSError as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(2) from None


if __name__ == '__main__':
    main()
