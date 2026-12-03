"""Recognize a submitted request in an actual synthetic-model tool response."""
import json
import re


def request_result(value):
    if isinstance(value, dict):
        if value.get('isError'):
            return None
        if value.get('state') == 'pending' and re.fullmatch(r'[0-9a-f]{32}', str(value.get('id', ''))):
            return value
        children = value.values()
    elif isinstance(value, list):
        children = value
    elif isinstance(value, str):
        try:
            return request_result(json.loads(value))
        except (ValueError, RecursionError):
            return None
    else:
        return None
    return next((found for child in children if (found := request_result(child))), None)


def model_request_result(payload):
    """Inspect tool results only, excluding prompts and tool-call arguments."""
    values=[item.get('output') for item in payload.get('input',[]) if item.get('type')=='function_call_output']
    for message in payload.get('messages',[]):
        content=message.get('content',[])
        if message.get('role')=='tool':
            values.append(content)
        elif isinstance(content,list):
            values += [item.get('content') for item in content if isinstance(item,dict) and item.get('type')=='tool_result' and not item.get('is_error')]
    for message in payload.get('contents',[]):
        values += [part['functionResponse'].get('response') for part in message.get('parts',[]) if 'functionResponse' in part]
    return request_result(values)


def verify_receipts(events, expected):
    observed={event['result_id'] for event in events if event.get('result_id')}
    if observed!={expected}:
        raise AssertionError(f'The model observed request IDs {sorted(observed)}; the host recorded {expected}.')
    return sorted(observed)
