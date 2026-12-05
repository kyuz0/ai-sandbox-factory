"""Configure FrostPi's standard dictation client through managed inference."""
import re

DEFAULTS = {'voice_input': False, 'voice_input_port': '', 'voice_input_model': '', 'voice_input_language': ''}


def settings(value):
    result = {key: value.get(key, default) for key, default in DEFAULTS.items()}
    if type(result['voice_input']) is not bool:
        raise ValueError('Enable voice input must be true or false.')
    for key in ('voice_input_port', 'voice_input_model', 'voice_input_language'):
        if not isinstance(result[key], (str, int)) or isinstance(result[key], bool):
            raise ValueError(f'{key} must be text.')
        result[key] = str(result[key]).strip()
    if result['voice_input']:
        port = result['voice_input_port']
        if not re.fullmatch(r'\d+', port) or not 1 <= int(port) <= 65535:
            raise ValueError('Voice input: enter a speech-to-text server port from 1 to 65535.')
        if not result['voice_input_model']:
            raise ValueError('Voice input: enter the speech-to-text model ID advertised by your server.')
    if any(ord(char) < 32 or ord(char) == 127 for key in ('voice_input_model', 'voice_input_language') for char in result[key]):
        raise ValueError('Voice input model and language cannot contain control characters.')
    return result


def port(config):
    if config.get('primary_agent', 'pi') != 'pi':
        return None
    value = settings(config.get('options', {}))
    return int(value['voice_input_port']) if value['voice_input'] else None


def allowlist(config, text):
    """The selected local speech service requires exactly this destination."""
    selected = port(config)
    if selected:
        from .sandbox import parse_rules
        if ('local-model.internal', selected) not in parse_rules(text):
            return text.rstrip() + f'\nlocal-model.internal:{selected}\n'
    return text


def editor_settings(config):
    from .inference import PORT
    value = settings(config.get('options', {}))
    selected = port(config)
    return {'frostpi.voiceInput.endpoint': f'http://127.0.0.1:{PORT}/r/local-{selected}/v1' if selected else '',
            'frostpi.voiceInput.model': value['voice_input_model'] if selected else '',
            'frostpi.voiceInput.language': value['voice_input_language'] if selected else ''}
