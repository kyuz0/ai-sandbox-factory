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
    calls={}
    for message in payload.get('contents',[]):
        for part in message.get('parts',[]):
            call=part.get('functionCall',{})
            arguments=call.get('args',{})
            if (call.get('name')=='sandbox_request' or call.get('name')=='call_mcp_tool'
                    and arguments.get('ServerName')=='factory_workspace' and arguments.get('ToolName')=='sandbox_request'):
                if isinstance(call.get('id'),str):
                    calls[call['id']]=call['name']
            response=part.get('functionResponse')
            if not response:
                continue
            value=response.get('response')
            if (not isinstance(response.get('id'),str) or response['id'] not in calls
                    or calls[response['id']]!=response.get('name')
                    or not isinstance(value,dict) or value.get('isError') or value.get('error')):
                continue
            values.append(value)
            # The pinned native client adds timestamps and hook notices around
            # MCP output. Decode its first JSON value only, and only for the
            # matching tool call, never a prompt or a trailing hook notice.
            if isinstance(value.get('output'),str):
                match=re.match(r'Created At: [^\n]+\nCompleted At: [^\n]+\n',value['output'])
                if match:
                    try:
                        decoded,_=json.JSONDecoder().raw_decode(value['output'][match.end():].lstrip())
                        values.append(decoded)
                    except ValueError:
                        pass
    return request_result(values)


def verify_receipts(events, expected):
    observed={event['result_id'] for event in events if event.get('result_id')}
    if observed!={expected}:
        raise AssertionError(f'The model observed request IDs {sorted(observed)}; the host recorded {expected}.')
    return sorted(observed)
