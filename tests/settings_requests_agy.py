"""Antigravity request-tool dispatch through the pinned synthetic provider harness."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from request_result_probe import model_request_result

MARKER = 'FACTORY REQUEST TOOL VERIFIED'

if os.environ.get('FACTORY_REQUEST_MODEL_FIXTURE'):
    from mitmproxy import http

    class SyntheticService:
        def request(self, flow):
            rpc = flow.request.path.split('?', 1)[0].split(':')[-1]
            directory = Path(os.environ['FACTORY_REQUEST_MODEL_FIXTURE'])
            if rpc == 'streamGenerateContent':
                body = flow.request.json()['request']
                declarations = [function for group in body.get('tools', []) for function in group.get('functionDeclarations', [])]
                name = next((function['name'] for function in declarations if function['name'].endswith('sandbox_request')), None)
                arguments = json.loads(Path('/fixture/case.json').read_text())
                wrapper = next((function for function in declarations if function['name'] == 'call_mcp_tool'), None)
                if name is None and wrapper:
                    required = {'ServerName', 'ToolName', 'Arguments'}
                    assert required <= wrapper['parameters']['properties'].keys(), wrapper
                    name = wrapper['name']
                    arguments = {'ServerName': 'factory_workspace', 'ToolName': 'sandbox_request', 'Arguments': arguments}
                receipt=model_request_result(body)
                observed = bool(receipt) if Path('/fixture/production-receiver').exists() else 'FACTORY_REQUEST_RECEIVER' in json.dumps(body.get('contents', []))
                tool_results=[part for message in body.get('contents',[]) for part in message.get('parts',[])
                              if 'functionResponse' in part or 'function_response' in part]
                issued=directory/'issued-tool'
                followup=issued.exists()
                with (directory / 'model-events.jsonl').open('a') as log:
                    log.write(json.dumps({'tool_names': [row['name'] for row in declarations],
                        'wrapper_schema':wrapper,'tool_results':tool_results,'result_observed':observed,
                        'result_id':(receipt or {}).get('id'),'followup':followup,
                        'last_contents':body.get('contents',[])[-2:]}) + '\n')
                parts = ([{'text': MARKER}] if observed else
                         [{'text':'FACTORY REQUEST TOOL FAILED: '+json.dumps(body.get('contents',[])[-2:])}] if followup else
                         [{'functionCall': {'name': name, 'args': arguments}}] if name else
                         [{'text': 'FACTORY REQUEST TOOL FAILED: request tool was not offered'}])
                issued.touch()
                value = {'response': {'candidates': [{'content': {'role': 'model', 'parts': parts}, 'finishReason': 'STOP'}]}}
                flow.response = http.Response.make(200, 'data: ' + json.dumps(value) + '\n\n', {'Content-Type': 'text/event-stream'})
                return
            if rpc == 'loadCodeAssist':
                value = {'cloudaicompanionProject': 'synthetic-project', 'currentTier': {'id': 'standard-tier'}}
            elif rpc == 'listExperiments':
                value = {'flags': [{'name': name, 'boolValue': True} for name in
                                   ('enable-customization-kind-hooks', 'enable-customization-kind-mcp')]}
            elif rpc == 'fetchAvailableModels':
                model = 'gemini-3-flash'
                value = {'models': {model: {'displayName': 'Synthetic model', 'displayProvider': 'Google', 'model': 'MODEL_PLACEHOLDER_M26'}},
                         'defaultAgentModelId': model, 'agentModelSorts': [{'displayName': 'Synthetic',
                         'groups': [{'displayName': 'Synthetic', 'modelIds': [model]}]}]}
            elif rpc == '/oauth2/v2/userinfo':
                value = {'email': 'synthetic@example.invalid', 'verified_email': True, 'id': 'synthetic-account'}
            else:
                value = {}
            flow.response = http.Response.make(200, json.dumps(value), {'Content-Type': 'application/json'})

    addons = [SyntheticService()]


def main():
    sys.path.insert(0, '/opt/primary')
    from agy_client import KEYRING, configure_browser, configure_hub_permissions, configure_search, native_preferences
    with tempfile.TemporaryDirectory(prefix='factory-request-agy-') as temporary:
        directory = Path(os.environ.get('FACTORY_REQUEST_EXTERNAL_PROXY') or temporary)
        home = Path(temporary) / 'home'
        home.mkdir()
        env = {**os.environ, 'HOME': str(home), 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + str(Path(temporary) / 'bus'),
               'AGY_CLI_DISABLE_AUTO_UPDATE': 'true'}
        subprocess.run(['dbus-daemon', '--session', '--address=' + env['DBUS_SESSION_BUS_ADDRESS'], '--fork', '--nopidfile'], env=env, check=True)
        subprocess.run(['gnome-keyring-daemon', '--unlock', '--components=secrets'], env=env, input=b'\n', check=True, stdout=subprocess.DEVNULL)
        profile = {'token': {'access_token': 'synthetic-google-access', 'refresh_token': 'synthetic-google-refresh',
                            'token_type': 'Bearer', 'expiry': '2099-01-01T00:00:00Z', 'expires_in': 3600},
                   'auth_method': 'consumer', 'id_token_email': 'synthetic@example.invalid'}
        subprocess.run(['secret-tool', 'store', '--label=Synthetic request fixture', *KEYRING],
                       env=env, input=json.dumps(profile).encode(), check=True)
        settings = json.loads(Path('/run/primary-runtime/settings.json').read_text())
        configure_browser(home / '.gemini', settings['browser'], settings['settings_requests'])
        configure_hub_permissions(home / '.gemini', settings)
        configure_search(home / '.gemini')
        proxy_environment = {**env, 'FACTORY_REQUEST_MODEL_FIXTURE': str(directory)}
        command = [str(Path(sys.executable).with_name('mitmdump')), '--listen-host', '127.0.0.1', '--listen-port', '19382',
                   '--set', 'confdir=' + str(directory / 'cert'), '--set', 'connection_strategy=lazy',
                   '--set', 'upstream_cert=false', '-s', str(Path(__file__).resolve())]
        external=bool(os.environ.get('FACTORY_REQUEST_EXTERNAL_PROXY'))
        with (nullcontext() if external else (directory / 'proxy.log').open('w')) as log:
            proxy = None if external else subprocess.Popen(command, env=proxy_environment, stdout=log, stderr=subprocess.STDOUT)
            try:
                certificate = directory / 'cert/mitmproxy-ca-cert.pem'
                while not certificate.exists():
                    if proxy is not None and proxy.poll() is not None:
                        raise RuntimeError('Synthetic Antigravity provider exited: ' + (directory / 'proxy.log').read_text())
                    time.sleep(.05)
                endpoint = 'http://127.0.0.1:19382'
                env.update(HTTPS_PROXY=endpoint, HTTP_PROXY=endpoint, https_proxy=endpoint, http_proxy=endpoint,
                           AGY_CA_CERT=str(certificate), SSL_CERT_FILE=str(certificate))
                result = subprocess.run(['/usr/local/bin/factory-agent', '--settings', json.dumps(native_preferences(settings)),
                                         '--print', 'Factory settings request fixture', '--output-format', 'json'],
                                        cwd='/workspace', env=env, text=True, capture_output=True, timeout=180)
                if result.returncode or MARKER not in result.stdout:
                    evidence = (directory / 'model-events.jsonl').read_text() if (directory / 'model-events.jsonl').exists() else 'No model requests reached the fixture.'
                    raise RuntimeError(f'Antigravity request fixture exited {result.returncode}: {result.stdout}\n{result.stderr}\n{evidence}\n'
                                       + (directory / 'proxy.log').read_text())
                assert json.loads((directory / 'model-events.jsonl').read_text().splitlines()[-1])['result_observed']
                Path('/tmp/model-events.jsonl').write_text((directory/'model-events.jsonl').read_text())
                print(MARKER, flush=True)
            finally:
                if proxy is not None:
                    proxy.terminate()
                    proxy.wait()


if __name__ == '__main__':
    main()
