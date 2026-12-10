"""One real user answer must authorize two successive reviewed Pi actions."""
import json
import queue
import subprocess
import threading
import time

process = subprocess.Popen(['pi', '--mode', 'rpc', '--provider', 'fixture', '--model', 'fixture-model', '--no-session'],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
lines, errors = queue.Queue(), []


def read_stdout():
    for line in process.stdout:
        lines.put(line)
    lines.put(None)


def read_stderr():
    errors.extend(process.stderr.readlines())


threading.Thread(target=read_stdout, daemon=True).start()
threading.Thread(target=read_stderr, daemon=True).start()
try:
    process.stdin.write(json.dumps({'id': 'trusted-answer', 'type': 'prompt',
        'message': 'RUN_APPROVAL_ANSWER Ask me before running the two checks.'}) + '\n')
    process.stdin.flush()
    events, questions = [], 0
    deadline = time.monotonic() + 180
    while True:
        line = lines.get(timeout=max(1, deadline - time.monotonic()))
        assert line is not None, errors
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        events.append(event)
        if event.get('type') == 'extension_ui_request' and event.get('method') in ('select', 'confirm', 'input'):
            assert event['method'] == 'select' and 'Run the two read-only checks?' in json.dumps(event), event
            questions += 1
            assert questions == 1, 'Asked again after the original user answer'
            choice = next(value for value in event['options'] if 'Run both' in value)
            process.stdin.write(json.dumps({'type': 'extension_ui_response', 'id': event['id'], 'value': choice}) + '\n')
            process.stdin.flush()
        if event.get('type') == 'agent_settled':
            break
        assert time.monotonic() < deadline, (errors, events[-5:])
    results = [event for event in events if event.get('type') == 'tool_execution_end']
    assert [event['toolName'] for event in results] == ['ask_user_question', 'bash_escalate', 'bash_escalate'], results
    assert all(not event.get('isError') for event in results), results
    assert questions == 1, questions
    assert 'Run both' in json.dumps(results[0]), results[0]
    assert 'ANSWER_CHECK_ONE' in json.dumps(results[1]), results[1]
    assert 'ANSWER_CHECK_TWO' in json.dumps(results[2]), results[2]
    print('PASS current Pi: one trusted answer, two successful reviewed actions, no second question', flush=True)
finally:
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
