"""Exercise current Pi browser handoff and isolation between two live sessions."""
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

clients = []
links = []
try:
    for marker in ('ONE', 'TWO'):
        process = subprocess.Popen(['pi', '--mode', 'rpc', '--provider', 'fixture', '--model', 'fixture-model', '--no-session', '--approve'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        clients.append(process)
        lines, errors, events = queue.Queue(), [], []

        def read_stdout(child=process, target=lines):
            for line in child.stdout:
                target.put(line)
            target.put(None)

        def read_stderr(child=process, target=errors):
            target.extend(child.stderr.readlines())

        threading.Thread(target=read_stdout, daemon=True).start()
        threading.Thread(target=read_stderr, daemon=True).start()

        def send(value):
            process.stdin.write(json.dumps(value) + '\n')
            process.stdin.flush()

        send({'id': 'viewer-' + marker, 'type': 'prompt', 'message': 'RUN_VIEWER_' + marker})
        deadline, questions = time.monotonic() + 180, 0
        while True:
            line = lines.get(timeout=max(1, deadline - time.monotonic()))
            assert line is not None, (marker, errors)
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            events.append(event)
            if event.get('type') == 'extension_ui_request' and event.get('method') in ('select', 'confirm', 'input'):
                assert event['method'] == 'select' and 'Open the live browser' in json.dumps(event), event
                questions += 1
                send({'type': 'extension_ui_response', 'id': event['id'], 'value': event['options'][0]})
            if event.get('type') == 'agent_settled':
                break
            assert time.monotonic() < deadline, (marker, errors, events[-5:])
        results = [event for event in events if event.get('type') == 'tool_execution_end']
        assert len(results) == 4, events
        assert not any(event.get('isError') for event in results), results
        assert [event['toolName'] for event in results] == ['browser', 'browser_viewer', 'ask_user_question', 'browser']
        assert 'VIEWER_' + marker in json.dumps(results[-1]), results
        assert questions == 1, questions
        link = next(event['result']['details']['url'] for event in results if event['toolName'] == 'browser_viewer')
        links.append(link)
    assert links[0] != links[1], 'Independent sessions received the same viewer URL'
    if os.environ.get('VIEWER_HOLD') == '1':
        staged = Path('/tmp/viewer-client-links.staged')
        staged.write_text(json.dumps(links))
        staged.replace('/tmp/viewer-client-links.json')
        deadline = time.monotonic() + 180
        while not Path('/tmp/viewer-client-finish').exists():
            assert all(child.poll() is None for child in clients), 'A client exited before viewer inspection'
            assert time.monotonic() < deadline, 'Host viewer inspection did not finish'
            time.sleep(0.1)
    print('PASS current Pi RPC: two live browser sessions, viewer links, one question each and state continuity', flush=True)
finally:
    for process in clients:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
