"""Let Hermes answer from its results when its native search counter fills."""
from functools import wraps
from threading import Lock


def _describe(tool, limit):
    function = tool.get('function', {})
    if function.get('name') != 'web_search':
        return tool
    guidance = (
        f' You have up to {limit} web_search calls per user turn, including parallel calls. '
        'Use only what you need. Stop early if you can answer. If still missing information, '
        'share findings with sources and ask for details or another round in a new user turn.'
    )
    return {**tool, 'function': {**function, 'description': function.get('description', '') + guidance}}


def _searched(messages):
    for message in reversed(messages):
        if message['role'] != 'tool':
            return any(call.get('function', {}).get('name') == 'web_search'
                       for call in message.get('tool_calls') or [])
    return False


def _progress(messages, used, limit):
    # Only the outgoing copy gets this note. Do not edit the transcript, the
    # frozen system prompt, the user's input or the stored tool response.
    remaining = max(0, limit - used)
    note = f'[Search budget: {used} of {limit} web searches used this turn, {remaining} left. '
    if remaining:
        note += 'Stop if you have enough. Count every call in a batch.]'
    else:
        note += (
            "Answer now in the user's language. Summarise verified findings with source links and say what remains "
            'uncertain. If nothing useful was found, say so. This limit is not a network or API '
            'failure. End with a short question asking for a specific missing detail or whether '
            'the user wants another search round. Wait for a new user message before searching again.]'
        )
    last = messages[-1]
    content = last['content']
    if isinstance(content, list):
        content = [*content, {'type': 'text', 'text': note}]
    else:
        content = f'{content}\n\n{note}'
    return [*messages[:-1], {**last, 'content': content}]


def install():
    from agent import turn_api_request
    from agent.tool_guardrails import ToolCallGuardrailController
    from hermes_cli import config

    check = ToolCallGuardrailController._check_loop_cap
    if getattr(check, '_factory_search_budget', False):
        return
    build = turn_api_request.build_planned_kwargs
    admission = Lock()

    # Discovery has already read the merged defaults. Refresh that cache
    # once, leaving raw preferences and last-known-good fallbacks intact.
    # A managed key would prevent users saving an explicit limit (even 0).
    with config._CONFIG_LOCK:
        config.DEFAULT_CONFIG['tool_loop_guardrails']['loop_caps']['max_web_searches'] = 10
        config._LOAD_CONFIG_CACHE.clear()

    @wraps(check)
    def check_cap(controller, tool_name, args, signature):
        if tool_name != 'web_search':
            return check(controller, tool_name, args, signature)
        # Hermes blocks the excess call AND ends the turn with a canned reply.
        # A steer refuses dispatch without setting that halt flag. Serialise
        # only counter admission, never the searches themselves.
        with admission:
            limit = controller.config.loop_caps.max_web_searches
            used = controller._turn_web_search_count
            if limit and used >= limit:
                return controller._steer(
                    'loop_web_search_cap', tool_name, used, signature,
                    message=f'Search allowance used ({limit}/{limit}). This call did not run. Answer from the results.')
            return check(controller, tool_name, args, signature)

    @wraps(build)
    def plan(agent, api_messages, tools_for_api):
        guard = agent._tool_guardrails
        limit = guard.config.loop_caps.max_web_searches
        used = guard._turn_web_search_count
        if limit and used and api_messages and api_messages[-1]['role'] == 'tool':
            if used >= limit or _searched(api_messages):
                api_messages = _progress(api_messages, used, limit)
            if used >= limit:
                # Give the model a final answer even on exact exhaustion.
                return build(agent, api_messages, [])
        if limit and tools_for_api:
            tools_for_api = [_describe(tool, limit) for tool in tools_for_api]
        return build(agent, api_messages, tools_for_api)

    check_cap._factory_search_budget = True
    ToolCallGuardrailController._check_loop_cap = check_cap
    turn_api_request.build_planned_kwargs = plan
