"""Finite maintenance operations for a saved sandbox and its reviewed lifecycle jobs."""
import asyncio
import json
import shlex
import subprocess
import sys

from . import (browser_editor, cli_recipes, container_updates, editor_settings, folders,
               frozen_inputs, host_platform, manager_jobs, operations, primary_workspace, sandbox)
from .manager_store import identifier

ACTIONS = {'container-updates': 'Update containers', 'rebuild': 'Rebuild sandbox',
           'stop-editor': 'Stop browser editor', 'primary-import': 'Copy sign-in from this computer'}


def workspace_status(config):
    from .manager_lifecycle import containers
    workspace = sandbox.names(config)[0]
    for container_id, name, status in containers(config):
        if name == workspace:
            return {'status': status, 'container_id': container_id}
    return {'status': 'missing', 'container_id': ''}


def metadata(application, name, expected=None):
    from .manager_lifecycle import validate_config
    with application.sandbox(name, expected) as (state, generation, config):
        validate_config(config, name)
        agent = primary_workspace.agent(config)
        return {'name': name, 'instance': generation, 'agent': agent,
                'default_client': editor_settings.load(state)['mode'],
                'browser_available': config['engine'] == 'podman' and 'browser' in editor_settings.modes(agent),
                'editor_running': bool(browser_editor.runtime(state)),
                'rebuild_title': rebuild_title(config), **workspace_status(config),
                'updates': container_updates.plan(config, state)}


def status(application, name, body):
    """Read the selected instance after a terminal handoff without starting it."""
    from .manager_lifecycle import validate_config
    if set(body) != {'instance'}:
        raise ValueError('Choose the sandbox instance whose current status you want to read.')
    with application.sandbox(name, identifier(body['instance'])) as (state, generation, config):
        validate_config(config, name)
        return {'name': name, 'instance': generation, **workspace_status(config),
                'editor_running': bool(browser_editor.runtime(state))}


def handoff(application, name, body):
    from .manager_lifecycle import check_recovery, validate_config
    if set(body) != {'action', 'instance'} or body['action'] not in ('open-cli', 'saved-cli', 'shell', 'primary-login'):
        raise ValueError('Choose the agent CLI or container shell for this sandbox.')
    with application.sandbox(name, identifier(body['instance'])) as (state, generation, config):
        validate_config(config, name)
        check_recovery(state)
        prefix = [*cli_recipes.command(), '--state-dir', str(application.store.root)]
        if body['action'] == 'primary-login':
            from . import manager_creation_followups
            agent = primary_workspace.agent(config)
            if primary_workspace.uses_inference(agent):
                raise ValueError(f'For {primary_workspace.AGENTS[agent]}, open Model Providers.')
            title = 'Sign in to ' + primary_workspace.AGENTS[agent]
            explanation = f'Run this command in a host terminal to sign in for {name}. It starts the sandbox if needed.'
            argv = [manager_creation_followups.sign_in_command(application, name, generation, config, state)]
        elif body['action'] == 'shell':
            argv = [[*prefix, 'up', name], [*prefix, 'shell', name]]
            title = 'Container shell'
            explanation = 'Run this in a host terminal to start the sandbox if needed and open its shell.'
        else:
            if body['action'] == 'saved-cli' and editor_settings.load(state)['mode'] != 'pi':
                raise ValueError('The saved editor choice changed. Refresh Sandboxes and choose Open again.')
            argv = [[*prefix, 'open', name, '--editor', 'cli']]
            title = editor_settings.modes(primary_workspace.agent(config))['pi']
            explanation = f'Run this in a host terminal to open {title} for {name}. Your saved editor choice is kept.'
        return {'name': name, 'instance': generation, 'action': body['action'], 'title': title,
                'explanation': explanation, 'argv': argv, 'command': ' && '.join(map(shlex.join, argv))}


def mcp_list(application, name, body):
    from .manager_lifecycle import check_recovery, validate_config
    if (set(body) != {'instance', 'container_id'} or not isinstance(body['container_id'], str)
            or not body['container_id']):
        raise ValueError('Choose the running Pi sandbox whose MCP connections you want to list.')
    with application.sandbox(name, identifier(body['instance'])) as (state, generation, config):
        validate_config(config, name)
        check_recovery(state)
        if primary_workspace.agent(config) != 'pi':
            raise ValueError('MCP connection listing is available for Pi sandboxes.')
        current = workspace_status(config)
        if current['status'] != 'running' or current['container_id'] != body['container_id']:
            raise ValueError('The reviewed Pi container is no longer running or was replaced. Refresh its status.')
        # Use the native exec working directory and the inspected container ID.
        # A manual same-name engine replacement cannot redirect this read.
        command = [config['engine'], 'exec', '--workdir', folders.container_cwd(config),
                   current['container_id'], 'pi', 'mcp', 'list', '--json']
        # Pi's report includes transport URLs and full server commands. Only
        # return the connection fields needed here, including on failure.
        result = sandbox.run(command, capture=True, check=False, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            report = json.loads(result.stdout)
            if not isinstance(report['servers'], list) or not isinstance(report['errors'], list):
                raise ValueError()
            lines = []
            for server in report['servers']:
                if (not isinstance(server['name'], str) or not isinstance(server['state'], str)
                        or not isinstance(server['tools'], list)):
                    raise ValueError()
                lines.append(f'{server["name"]}: {server["state"]} ({len(server["tools"])} tools)')
            if report['errors']:
                lines.append(f'Pi reported {len(report["errors"])} MCP configuration errors. Check the MCP configuration in this sandbox.')
        except (KeyError, TypeError, ValueError):
            raise ValueError(f'Pi MCP connection listing exited with status {result.returncode} without a valid server report. '
                             'Check the installed Pi version and its MCP configuration in this sandbox.') from None
        if result.returncode:
            lines.append(f'Pi MCP connection listing exited with status {result.returncode}.')
        return {'name': name, 'instance': generation, 'container_id': current['container_id'],
                'exit_code': result.returncode, 'output': '\n'.join(lines) or 'No MCP servers configured.'}


def rebuild_title(config):
    return 'Rebuild sandbox' if frozen_inputs.saved_profile_only(config) else 'Update sources and recreate'


def reviewed(action, config, state):
    """Return the native operation inputs and the corresponding review text."""
    title = ACTIONS[action]
    if action == 'primary-import':
        agent = primary_workspace.agent(config)
        if agent == 'pi' or not primary_workspace.can_copy_sign_in(agent):
            raise ValueError('This agent cannot copy a sign-in on this computer.')
        return {'agent': agent}, title, [
            f'Start {config["name"]} if needed and replace its {primary_workspace.AGENTS[agent]} sign-in with the current one from this computer.',
            'The account will be available to the coding agent in this sandbox.']
    if action == 'container-updates':
        update = container_updates.plan(config, state)
        if update['status'] != 'available':
            raise ValueError(update.get('reason') or 'No container update is available for this sandbox.')
        labels = container_updates.labels(update)
        summary = ['Update ' + labels + '.', *update['effects'], 'A stopped sandbox stays stopped.']
        if update.get('notice'):
            summary.insert(0, update['notice'])
        if update.get('unknown'):
            summary.append('Cannot compare ' + ', '.join(update['unknown']) + '.')
        return {'revision': update['revision']}, title, summary
    if action == 'stop-editor':
        editor = browser_editor.runtime(state)
        if not editor:
            raise ValueError('There is no ready browser editor to stop. Refresh the sandbox status.')
        return {'editor': manager_jobs.digest({key: editor[key] for key in ('pid', 'container', 'token')})}, title, [
            'Stop the browser editor and its toolbar. The main agent sandbox keeps its current running state.']
    title = rebuild_title(config)
    binding = {}
    source_label = 'its saved profile'
    if not frozen_inputs.saved_profile_only(config):
        saved = sandbox.selected_profile(config)
        from . import registry
        source = registry.profile_alias(saved)
        if source in operations.profile_titles():
            source_label = f'the current Library profile {source}'
        else:
            source = saved['path']
        binding = {'profile': source, 'digest': sandbox.load_profile(source)['digest']}
    return binding, title, [
        f'Rebuild {config["name"]} using {source_label} and the installed Factory software.',
        'Running tasks, terminals and browser processes in the main agent sandbox stop after the build.',
        'A stopped sandbox stays stopped. Running profile services and their application data are kept.']


def check(plan, config, state):
    if plan['action'] in ACTIONS:
        binding, _, _ = reviewed(plan['action'], config, state)
        if binding != plan.get('maintenance'):
            raise ValueError('The reviewed maintenance operation changed. Review the current sandbox again.')


def execute(plan, service, name, log):
    """Run the same finite command as the TUI, with the worker's inherited lifecycle lock."""
    action = plan['action']
    if action == 'container-updates':
        # This receiver checks the revision again and invokes container_update_apply.apply.
        args = ['update-containers', name, '--revision', plan['maintenance']['revision']]
    elif action == 'rebuild':
        args = ['recreate', name]
        if 'profile' in plan['maintenance']:
            args.extend(['--profile', plan['maintenance']['profile']])
    elif action == 'stop-editor':
        args = ['browser-editor', name, '--stop']
    elif action == 'primary-import':
        # The CLI reads and installs the private sign-in. Never capture its output in Jobs.
        try:
            service.run(['primary-import', name], lambda line: None)
        except Exception:
            raise ValueError('Could not confirm the sign-in copy. Check the host account and the sandbox before retrying.') from None
        return
    else:
        raise ValueError('Choose a reviewed sandbox maintenance operation.')
    service.run(args, log)


async def read_mcp(application, name, body):
    from .manager_diagnostics import finish_read, window
    command = host_platform.python_command(__name__, str(application.store.root), name)
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True))
    process = stderr = None
    complete = False
    try:
        process = await asyncio.shield(spawn)
        stderr = asyncio.create_task(window(process.stderr))
        process.stdin.write(json.dumps(body).encode())
        await process.stdin.drain()
        process.stdin.close()
        raw = await process.stdout.read()
        code = await process.wait()
        complete = True
        if not raw:
            raise ValueError(f'The Pi MCP reader exited with status {code} without a result. Refresh Maintenance and retry.')
        result = json.loads(raw)
        if 'error' in result:
            raise ValueError(result['error'])
        if (code or result.get('name') != name or result.get('instance') != body.get('instance')
                or result.get('container_id') != body.get('container_id')):
            raise ValueError('The Pi MCP reader did not confirm the selected sandbox and container. Refresh Maintenance.')
        return result
    finally:
        await finish_read(spawn, process, stderr, complete)


if __name__ == '__main__':
    from .manager_application import Application
    from .manager_lifecycle import diagnostic
    root, name = sys.argv[1:]
    application = Application(root)
    try:
        print(json.dumps(mcp_list(application, name, json.load(sys.stdin))), flush=True)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({'error': diagnostic(str(error))}), flush=True)
        raise SystemExit(1) from None
    finally:
        application.close()
