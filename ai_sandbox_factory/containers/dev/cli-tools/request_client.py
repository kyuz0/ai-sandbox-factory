"""Fixed request-only client used by the CLI, Pi and native workspace tools."""
import argparse
import json
from pathlib import Path
import socket
import sys

# -I excludes both PYTHONPATH and the script directory. Load only image-owned
# sibling files, never modules from the workspace or caller environment.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import request_contract as contract

CONFIGURATIONS = (Path('/opt/pi-security/config/settings-request.json'),
                  Path('/run/primary-runtime/settings-request.json'))
SOCKET = '/run/settings-requests/api.sock'
# Match the existing browser-control frame deadline. A stalled receiver must
# release an in-flight tool rather than retain its process/socket indefinitely.
READ_SECONDS = 60


def configuration():
    for path in CONFIGURATIONS:
        try:
            value = contract.loads(path.read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read settings-request configuration: {error}. Reopen the sandbox from Factory.') from None
        contract.exact(value, ('version', 'token'), label='Settings-request configuration')
        token = value['token']
        if (type(value['version']) is not int or value['version'] != contract.VERSION
                or not isinstance(token, str) or len(token) != 43 or not token.isascii()):
            raise ValueError('Settings-request configuration has an unsupported format. Reopen the sandbox from Factory.')
        return value
    raise ValueError('Settings requests are not installed in this sandbox. Ask the user to check Container updates in Factory.')


def call(action, body):
    settings = configuration()
    payload = contract.frame({'version': contract.VERSION, 'token': settings['token'], 'action': action, 'body': body})
    try:
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(READ_SECONDS)
            channel.connect(SOCKET)
            channel.sendall(payload)
            with channel.makefile('rb') as stream:
                data = stream.readline(contract.FRAME_BYTES + 1)
            if not data.endswith(b'\n') or len(data) > contract.FRAME_BYTES:
                raise ValueError('Settings-request receiver returned an incomplete or oversized JSON frame. Check the receiver in Factory and retry status.')
    except OSError as error:
        operation = {'schema': 'read available settings changes', 'status': 'check request status',
                     'submit': 'submit the settings request', 'cancel': 'cancel the settings request'}[action]
        raise ValueError(f'Cannot {operation}: {error}. '
                         'Use the sandbox_request tool when inner Bash restrictions are active; '
                         'otherwise ask the user to check the request service in Factory.') from None
    response = contract.loads(data)
    contract.exact(response, ('ok',), ('result', 'error', 'request_id'), label='Settings-request response')
    if response['ok'] is not True:
        message = response.get('error')
        if isinstance(message, str) and isinstance(response.get('request_id'), str):
            message += ' [request ' + response['request_id'] + ']'
        raise ValueError(message if isinstance(message, str) else 'Settings-request receiver rejected the operation without a diagnostic. Check its logs in Factory.')
    if 'result' not in response:
        raise ValueError('Settings-request receiver omitted the result. Check its logs in Factory, then retry status.')
    if action == 'status':
        # Factory publishes a small, read-only snapshot. Only the host can
        # resolve its opaque revision or operate the corresponding machine.
        for path in CONFIGURATIONS:
            if not path.is_file():
                continue
            try:
                response['result']['scratch'] = contract.loads(path.with_name('scratch-status.json').read_bytes())
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                response['result']['scratch'] = {'state': 'unavailable', 'ready': False}
            break
    return response['result']


def read_input():
    data = sys.stdin.buffer.read(contract.FRAME_BYTES + 1)
    if len(data) > contract.FRAME_BYTES:
        raise ValueError(f'Settings-request input exceeds the {contract.FRAME_BYTES}-byte JSON frame. Submit a smaller request.')
    return contract.loads(data)


def main():
    parser = argparse.ArgumentParser(description='Ask the user to change sandbox settings through Factory.')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('schema', help='Show supported request fields and current availability')
    submit = commands.add_parser('submit', help='Submit one settings request as JSON on stdin')
    submit.add_argument('--stdin', required=True, action='store_true')
    status = commands.add_parser('status', help='Check the current or most recent request')
    status.add_argument('id', nargs='?')
    cancel = commands.add_parser('cancel', help='Cancel a pending request')
    cancel.add_argument('id')
    commands.add_parser('tool-schema', help=argparse.SUPPRESS)
    commands.add_parser('tool', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.action == 'tool-schema':
        result = contract.tool_schema()
    else:
        if args.action == 'tool':
            action, body = contract.tool_call(read_input())
        elif args.action == 'submit':
            action, body = 'submit', contract.validate(read_input())
        else:
            action = args.action
            body = {'id': contract.identifier(args.id)} if getattr(args, 'id', None) else {}
        result = call(action, body)
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        print(f'Settings request: {error}', file=sys.stderr)
        raise SystemExit(1)
