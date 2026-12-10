"""Shared prompt choices retain a custom draft independently of Library copies."""
from . import prompt_library, registry, settings_catalog

FIELDS = frozenset(('prompt_choice', 'prompt_name', 'prompt_text'))


def defaults(current):
    return {'prompt_choice': 'saved:' + prompt_library.revision(current) if current else 'none',
            'prompt_name': current['name'] if current else '', 'prompt_text': current['text'] if current else ''}


def describe(current):
    choices = [(settings_catalog.NO_SYSTEM_PROMPT_ADD_ON, 'none'), ('Custom instructions', 'custom')]
    previews = {}
    if current:
        key = 'saved:' + prompt_library.revision(current)
        choices.insert(1, (current['name'] + ' · sandbox copy', key))
        previews[key] = current
    for key, value in sorted(prompt_library.entries().items(), key=lambda item: item[1]['name'].casefold()):
        choice = 'library:' + key + ':' + prompt_library.revision(value)
        choices.append((value['name'] + ' · Library', choice))
        previews[choice] = value
    selected = defaults(current)
    return {'id': 'prompt', 'label': settings_catalog.SYSTEM_PROMPT_LABEL,
            'description': 'Adds instructions to the agent’s usual prompt. Choosing another source keeps your custom draft.',
            'prompt_previews': previews,
            'fields': [{'key': 'prompt_choice', 'label': 'Prompt add-on', 'type': 'select', 'value': selected['prompt_choice'], 'choices': choices},
                       {'key': 'prompt_name', 'label': 'Custom add-on name', 'type': 'text', 'value': selected['prompt_name'], 'visible_when': {'prompt_choice': 'custom'}},
                       {'key': 'prompt_text', 'label': 'Custom instructions', 'type': 'textarea', 'value': selected['prompt_text'], 'visible_when': {'prompt_choice': 'custom'}}]}


def resolve(values, current):
    if not isinstance(values, dict) or values.keys() - FIELDS or any(not isinstance(value, str) for value in values.values()):
        raise ValueError('Prompt choices accept only the selected source, custom name and instruction text. Keep the draft and reload the displayed form.')
    selected = {**defaults(current), **values}
    choice = selected['prompt_choice']
    if choice == 'none':
        return None
    if choice == 'custom':
        try:
            return prompt_library.prompt({'name': selected['prompt_name'], 'text': selected['prompt_text']})
        except ValueError as error:
            raise ValueError(f'Cannot apply custom prompt instructions: {error} Complete the custom name and instructions; your draft is kept.') from error
    if current and choice == 'saved:' + prompt_library.revision(current):
        return current
    if choice.startswith('library:') and ':' in choice.removeprefix('library:'):
        key, expected = choice.removeprefix('library:').rsplit(':', 1)
        with registry.locked() as base:
            value = prompt_library.entries(base).get(key)
            if value is not None and prompt_library.revision(value) == expected:
                return value
    raise ValueError('This saved prompt choice changed or was removed. Choose its current Library entry or edit custom instructions, then review again; your draft is kept.')


def prepare(state, values):
    current = prompt_library.selection(state)
    selected = resolve(values, current)
    changed = selected != current
    return {'operation': 'assign-prompt', 'title': settings_catalog.SYSTEM_PROMPT_LABEL,
            'prompt': {'value': selected, 'expected': current} if changed else None,
            'summary': ([{'label': 'Add-on', 'type': 'text', 'before': current['name'] if current else settings_catalog.NO_SYSTEM_PROMPT_ADD_ON,
                         'after': selected['name'] if selected else settings_catalog.NO_SYSTEM_PROMPT_ADD_ON},
                        {'label': 'Instructions', 'type': 'textarea', 'before': current['text'] if current else '', 'after': selected['text'] if selected else ''}]
                       if changed else []),
            'completion': 'The prompt add-on was saved. Pi reads it on its next turn; other agents use it when next opened.'}
