"""Reusable system prompts and the saved copy assigned to each sandbox."""

import json
import hashlib
import os
from pathlib import Path
import uuid

from . import registry
from .request_access import _write as durable_json

LIBRARY_FILE = 'system-prompts.json'
SANDBOX_FILE = 'runtime-config/sandbox-system-prompt.json'
_UNREVIEWED = object()


def revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class InvalidPrompt(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


class AssignmentUncertain(RuntimeError):
    """The previous prompt could not be confirmed after a failed publication."""


def _remove_durable(path):
    path.unlink(missing_ok=True)
    try:
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return  # Publication failed before creating the runtime directory.
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prompt(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.keys() != {'name', 'text'}:
        raise ValueError('An add-on needs a name and instructions.')
    name, text = value['name'], value['text']
    if not isinstance(name, str) or not name.strip():
        raise InvalidPrompt('name', 'Enter a name.')
    if any(not character.isprintable() for character in name):
        raise InvalidPrompt('name', 'Use a single line for the name.')
    if not isinstance(text, str) or not text.strip() or '\x00' in text:
        raise InvalidPrompt('text', 'Enter the instructions to add.')
    return {'name': name.strip(), 'text': text.strip()}


def entries(base=None):
    path = (base or registry.root()) / LIBRARY_FILE
    try:
        values = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError(f'Cannot read system prompt add-ons from {path}: {error}. Correct the saved JSON and retry; its current file is kept.') from error
    if not isinstance(values, dict) or any(not isinstance(value, dict) for value in values.values()):
        raise ValueError(f'System prompt add-ons in {path} must be a JSON object whose entries contain name and text objects. Correct the saved structure and retry; its current file is kept.')
    result = {}
    for key, value in values.items():
        if not key:
            raise ValueError(f'Prompt add-ons in {path} contain an empty entry ID. Give that entry a nonempty ID before editing; its saved instructions are kept.')
        try:
            result[key] = prompt(value)
        except ValueError as error:
            raise ValueError(f'Cannot read prompt add-on {key!r} in {path}: {error}. Correct its name and instructions, then retry; the saved file is kept.') from error
    return result


def save(name, text, key=None, *, expected=_UNREVIEWED, expected_root=None):
    value = prompt({'name': name, 'text': text})
    with registry.locked(**({'expected_root': expected_root} if expected_root is not None else {})) as base:
        values = entries(base)
        if expected is not _UNREVIEWED and revision(values.get(key)) != expected:
            raise registry.RegistryChanged('This prompt add-on changed after review. Reopen its current instructions; no Library entry was changed.')
        if key is not None and key not in values:
            raise ValueError('This add-on was removed. Close the editor and add it again.')
        if any(saved['name'].casefold() == value['name'].casefold() for other, saved in values.items() if other != key):
            raise InvalidPrompt('name', 'An add-on with that name already exists.')
        key = key or uuid.uuid4().hex
        values[key] = value
        durable_json(base / LIBRARY_FILE, values)
        return key


def remove(key, *, expected=_UNREVIEWED, expected_root=None):
    with registry.locked(**({'expected_root': expected_root} if expected_root is not None else {})) as base:
        values = entries(base)
        if expected is not _UNREVIEWED and revision(values.get(key)) != expected:
            raise registry.RegistryChanged('This prompt add-on changed after review. Review its current instructions before removing it; no Library entry was removed.')
        if values.pop(key, None) is not None:
            durable_json(base / LIBRARY_FILE, values)


def _stored(state):
    try:
        return json.loads((Path(state) / SANDBOX_FILE).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None


def _custom(value):
    return prompt(value['custom'] if isinstance(value, dict) and 'custom' in value else value)


def selection(state):
    return _custom(_stored(state))


def _with_connectors(state, custom):
    try:
        summary = (state / 'runtime-config/connectors-prompt.md').read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        return custom
    text = custom['text'] + '\n\n' + summary if custom else summary
    # Existing Pi extensions read "text". The picker and sandbox copies use the original selection.
    return {'name': custom['name'] if custom else 'Sandbox connectors', 'text': text, 'custom': custom}


def refresh_connectors(state):
    state = Path(state)
    if not (state / SANDBOX_FILE).exists() and not (state / 'runtime-config/connectors-prompt.md').exists():
        return
    with registry.locked():
        stored = _stored(state)
        combined = _with_connectors(state, _custom(stored))
        if stored != combined:
            durable_json(state / SANDBOX_FILE, combined)


def assign(state, value, *, expected=_UNREVIEWED):
    from . import primary_agents, runtime_context
    from .connectors.context import write_text
    state = Path(state)
    value = prompt(value)
    with registry.locked():
        previous = _stored(state)
        if expected is not _UNREVIEWED and _custom(previous) != expected:
            raise registry.RegistryChanged('The sandbox prompt add-on changed after review. Review its current copy before applying; its saved instructions were kept.')
        if _custom(previous) == value:
            return False
        prompt_file = state / SANDBOX_FILE
        existed = prompt_file.exists()
        # Existing native chats read this reference when their next turn receives an update.
        references = {}
        if (state / 'primary-runtime/context.md').is_file():
            for directory in ('primary-agent', 'primary-runtime'):
                path = state / directory / 'context.md'
                references[path] = path.read_text() if path.is_file() else ''
        published = {state / directory / filename: None
                     for directory in ('runtime-config', 'primary-runtime')
                     for filename in ('sandbox-context.md', 'sandbox-state.json')}
        for path in published:
            if path.is_file():
                published[path] = path.read_text()
        try:
            durable_json(prompt_file, _with_connectors(state, value))
            if references:
                config = json.loads((state / 'config.json').read_text())
                primary_agents.write_context(config, state)
            runtime_context.publish_saved(state)
        except Exception as error:
            failures = []
            try:
                if existed:
                    durable_json(prompt_file, previous)
                else:
                    _remove_durable(prompt_file)
            except Exception as recovery:
                failures.append(f'Cannot restore prompt copy at {prompt_file}: {recovery}')
            for path, text in references.items():
                try:
                    write_text(path, text)
                except Exception as recovery:
                    failures.append(f'Cannot restore agent context at {path}: {recovery}')
            for path, text in published.items():
                try:
                    current = path.read_text() if path.exists() else None
                    if current != text:
                        if text is None:
                            _remove_durable(path)
                        else:
                            write_text(path, text)
                    if (path.read_text() if path.exists() else None) != text:
                        raise OSError('The restored contents differ from the previous published context')
                except Exception as recovery:
                    failures.append(f'Cannot restore published sandbox context at {path}: {recovery}')
            if failures:
                raise AssignmentUncertain(f'Cannot publish the prompt add-on: {error}. '
                    + ' '.join(failures) + ' The active instructions are uncertain. Review the current sandbox copy and context before explicitly retrying; Factory will not replay this change.') from error
            raise
    return True
