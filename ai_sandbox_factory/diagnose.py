"""Inspect saved and live sandbox connections without sending a model prompt."""
from pathlib import Path
import shutil
import subprocess

from . import inference, sandbox


def _probe(config, container, *args):
    try:
        result = subprocess.run([config['engine'], 'exec', container['Id'], *args],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


# Probe only the fixed, read-only catalogue through the workspace's actual
# inference bridge. Never read a key, follow a redirect or display model output.
_CATALOGUE = """
const http = require('node:http');
const request = http.get(process.argv[1], response => {
  process.exit(response.statusCode === 200 ? 0 : 1);
});
request.on('error', () => process.exit(1));
setTimeout(() => process.exit(1), 3000).unref();
"""


def check(config, state):
    issues = []
    checks = []
    repair = []
    free = shutil.disk_usage(state).free
    if free < 1024**3:
        issues.append('Less than 1 GiB is free on the Factory state drive. Free space before building images.')
    else:
        checks.append(f'{free / 1024**3:.1f} GiB free on the Factory state drive.')
    if not Path(config['workspace']).is_dir():
        issues.append('The workspace folder is unavailable. Check its path and mounted drive.')
    else:
        checks.append('Workspace folder found.')
    dev, gateway = sandbox.names(config)[:2]
    workspace = sandbox.inspect(config, dev)
    running = bool(workspace and workspace['State']['Running'])
    if not running:
        issues.append('The workspace is stopped or missing. Start the sandbox and check again.')
    elif not _probe(config, workspace, 'true'):
        issues.append('The workspace is marked running but cannot run commands. Check the container logs.')
        running = False
    else:
        checks.append('Workspace responds to commands.')

    if sandbox.network_mode(config) != 'unrestricted' and not config.get('local_model_gateway'):
        rules = (Path(state) / 'allowlist.txt').read_text()
        missing = [f'{host}:{port}' for host, port in sandbox.parse_rules(rules) if host == 'local-model.internal']
        if missing:
            issues.append(f'Allowed destinations include {", ".join(missing)}, but the host gateway is disabled. '
                          'Request these destinations again to review and enable the connection.')

    if sandbox.needs_gateway(config):
        proxy = sandbox.inspect(config, gateway)
        policy = sandbox.local_policy_update(config, state)
        if policy is not None:
            issues.append('The gateway rules do not match the saved sandbox settings.')
            repair.append('policy')
        if running:
            if not proxy or not proxy['State']['Running']:
                issues.append('The network gateway is stopped or missing.')
                repair.append('gateway')
            elif not _probe(config, proxy, 'bash', '-c', sandbox.GATEWAY_PROBE):
                issues.append('The gateway socket or proxy listener is unavailable.')
                repair.append('gateway')
            else:
                checks.append('Gateway socket and listener respond.')

    if running and inference.enabled(config):
        worker = sandbox.inspect(config, inference.names(config)[0])
        if not worker or not worker['State']['Running']:
            issues.append('The model service is stopped or missing.')
            repair.append('inference')
        elif not _probe(config, worker, 'node', '-e', inference.PROBE):
            issues.append('The model service is running but its socket is not responding.')
            repair.append('inference')
        elif config.get('local_model_gateway') and not repair and not _probe(
                config, worker, 'test', '-S', '/run/egress/proxy.sock'):
            issues.append('The model service cannot see the network socket. Check its gateway mount.')
        elif not repair:
            checks.append('Model service responds.')
            if config.get('local_model_ports'):
                ports = sandbox.local_model_ports(config['local_model_ports'])
                for port in ports[:8]:
                    url = f'http://127.0.0.1:{inference.PORT}/r/{inference.local_route_id(port)}/v1/models'
                    if _probe(config, workspace, 'node', '-e', _CATALOGUE, url):
                        checks.append(f'Local model catalogue on port {port} responded.')
                    else:
                        issues.append(f'Cannot read the model catalogue on port {port}. Check the server, port and API key.')
                if len(ports) > 8:
                    issues.append('Only the first eight ports were checked. Use Models to check the others.')
    return {'checks': checks, 'issues': issues, 'repair': repair if running else []}


def recover(config, state):
    """Called under lifecycle ownership. Never restart a workspace or submit a prompt."""
    if (state / 'profile-preparation').exists():
        raise ValueError('Finish the interrupted profile change before repairing connections.')
    actions = check(config, state)['repair']
    if not actions:
        raise ValueError('No automatic repair is currently available. Run Diagnose again.')
    proxy = sandbox.names(config)[1]
    if 'gateway' in actions or 'policy' in actions:
        current = sandbox.inspect(config, proxy)
        if current:
            changed = sandbox.restore_local_policy(config, state, current)
            if not changed or not current['State']['Running']:
                sandbox.resume_existing(config, proxy, current)
            sandbox.ensure_gateway(config)
        else:
            sandbox.create_gateway(config, state, sandbox.parse_rules((state / 'allowlist.txt').read_text()))
    if 'inference' in actions:
        worker = inference.names(config)[0]
        current = sandbox.inspect(config, worker)
        if current and current['State']['Running']:
            sandbox.restart_existing(config, worker)
        inference.up(config, state)
    result = check(config, state)
    if result['issues']:
        raise ValueError('After repair: ' + ' '.join(result['issues']))
    return result
