"""Hermes speech output, configured independently of chat and dictation."""
import base64
import http.client
import json
import re

from . import voice_input

DEFAULTS = {'voice_output': False, 'voice_output_source': 'local', 'voice_output_port': '',
            'voice_output_model': '', 'voice_output_voice': ''}
SOURCES = (('Local speech server', 'local'), ('OpenRouter', 'openrouter'))
CATALOGUE = voice_input.ENDPOINTS['openrouter'] + '/audio/speech/models'


# The local Qwen3-TTS Base endpoint does not list named voices. Hermes passes a single
# voice ID, so use that slot for the language and translate at the HTTP boundary.
QWEN_LANGUAGES = {'en': 'English', 'it': 'Italian'}


def language_choice(source, model):
    return source == 'local' and model == 'qwen3-tts'


def local_port(value):
    if not re.fullmatch(r'[0-9]{1,5}', str(value)) or not 1 <= int(value) <= 65535:
        raise ValueError('Voice output requires a server port from 1 to 65535.')
    return int(value)


def settings(value):
    result = {key: value.get(key, default) for key, default in DEFAULTS.items()}
    enabled = result['voice_output']
    if type(enabled) is not bool:
        raise ValueError('Enable voice output must be true or false.')
    for key in DEFAULTS.keys() - {'voice_output'}:
        item = result[key]
        if key == 'voice_output_port' and type(item) is int:
            item = str(item)
        if not isinstance(item, str) or len(item) > 256 or (item and not item.isprintable()):
            raise ValueError('Voice output fields must be plain text of at most 256 characters.')
        result[key] = item.strip()
    source = result['voice_output_source']
    if source not in ('local', 'openrouter'):
        raise ValueError('Choose a local speech server or OpenRouter for voice output.')
    if enabled:
        if source == 'local':
            local_port(result['voice_output_port'])
        if language_choice(source, result['voice_output_model']) and result['voice_output_voice'] not in QWEN_LANGUAGES:
            raise ValueError('Choose English or Italian as the speech language for Qwen3-TTS.')
        if source == 'local' and result['voice_output_model'].lower() == 'kokoro' and result['voice_output_voice'] in QWEN_LANGUAGES:
            raise ValueError('Choose a Kokoro voice instead of a language code.')
        if not result['voice_output_model'] or not result['voice_output_voice']:
            raise ValueError('Choose a text-to-speech model and a voice, or enter their IDs.')
    return result


def selected(config):
    if config.get('primary_agent') == 'hermes':
        value = settings(config.get('options', {}))
        if value['voice_output']:
            return value


def port(config):
    value = selected(config)
    if value and value['voice_output_source'] == 'local':
        return local_port(value['voice_output_port'])


def hosted(config):
    value = selected(config)
    return bool(value and value['voice_output_source'] == 'openrouter')


def runtime(config):
    from .inference import PORT
    value = selected(config)
    if not value:
        return None
    number = port(config)
    if not number and 'openrouter' not in {**config.get('hosted_connections', {}), **config.get('_hosted_changes', {})}:
        raise ValueError('Connect OpenRouter in Model providers before enabling hosted voice output.')
    route = f'local-{number}/v1' if number else 'openrouter/api/v1'
    return {'base_url': f'http://127.0.0.1:{PORT}/r/{route}', 'model': value['voice_output_model'],
            'voice': value['voice_output_voice'], 'local': bool(number)}


def _ids(values):
    return sorted({v for v in values if isinstance(v, str) and v.strip() == v and v.isprintable() and 0 < len(v) <= 256})


def _speech_endpoints(row):
    for endpoint in row.get('endpoints', []):
        for output in endpoint.get('output_modalities', []):
            if output.get('type') == 'speech':
                params = output.get('supported_parameters', {})
                if {'pcm', 'mp3'} <= set(params.get('response_format', {}).get('values', [])):
                    yield params


def catalogue(source, *, port='', model=''):
    """An empty model requests model IDs. A selected model requests its voice IDs."""
    if source == 'local':
        url = f'http://127.0.0.1:{local_port(port)}'
        data, _ = voice_input._get(url + '/v1/models')
        models = _ids(row.get('id') for row in data['data'] if isinstance(row, dict)
                      and isinstance(row.get('architecture'), dict)
                      and row['architecture'].get('output_modalities') in (['audio'], ['speech']))
        if not model:
            return models
        if model not in models:
            raise ValueError('This server did not advertise that speech model. Check the port or enter a voice ID.')
        if language_choice(source, model):
            return list(QWEN_LANGUAGES)
        props, _ = voice_input._get(url + '/props')
        voices = props.get('voices')
        if not isinstance(voices, list):
            raise ValueError('This server did not list its voices. Enter a voice ID manually.')
        return _ids(voices)
    if source != 'openrouter' or port:
        raise ValueError('Choose a local speech server and port or OpenRouter.')
    if not model:
        data, _ = voice_input._get(CATALOGUE)
        return _ids(row.get('id') for row in data['data'] if any(_speech_endpoints(row)))
    if not re.fullmatch(r'[\w-]+/[\w][\w.-]*', model, re.ASCII):
        raise ValueError('Choose an OpenRouter speech model such as hexgrad/kokoro-82m.')
    row, _ = voice_input._get(CATALOGUE + '/' + model)
    return _ids(v for params in _speech_endpoints(row) for v in params.get('voice', {}).get('values', []))


def discover(body):
    if not isinstance(body, dict) or set(body) != {'source', 'port', 'model'} or not all(
            isinstance(v, str) and len(v) <= 256 for v in body.values()):
        raise ValueError('Speech output discovery accepts a source, port and model ID only.')
    try:
        return {'models': catalogue(**body)}
    except (TypeError, AttributeError, KeyError) as error:
        raise ValueError('Invalid speech catalogue. Enter the ID manually or check the server.') from error


def preview(body):
    """Only send a fixed public phrase to a verified loopback speech server."""
    if not isinstance(body, dict) or set(body) != {'port', 'model', 'voice'}:
        raise ValueError('Choose the local port, model and voice to test.')
    port = local_port(body['port'])
    if not body['model'] or body['voice'] not in discover({'source': 'local', 'port': str(port), 'model': body['model']})['models']:
        raise ValueError('Choose a voice advertised by the selected model.')
    sample = {'input': 'Hello, this is a voice test from Hermes.'}
    if body['model'].lower() == 'kokoro' and body['voice'] in ('if_sara', 'im_nicola'):
        # Fixed pronunciation of “Ciao, questa è una prova della voce italiana.”
        sample = {'raw_prompt': True, 'input': 'ʧˈao, kwˈesta ˈɛ ˌʊna prˈɔva dˌella vˈoʧe italiˈana.'}
    if language_choice('local', body['model']):
        sample['lang'] = body['voice']
        if body['voice'] == 'it':
            sample['input'] = 'Ciao, questa è una prova della voce italiana.'
    else:
        sample['voice'] = body['voice']
    request = json.dumps({'model': body['model'], 'response_format': 'wav', **sample})
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    try:
        client.request('POST', '/v1/audio/speech', request, {'Content-Type': 'application/json'})
        response = client.getresponse()
        audio = response.read(2_000_001)
        if response.status != 200 or len(audio) > 2_000_000 or audio[:4] != b'RIFF' or audio[8:12] != b'WAVE':
            raise ValueError('The speech server did not return a playable WAV. Check the model and voice.')
        return {'audio': 'data:audio/wav;base64,' + base64.b64encode(audio).decode('ascii')}
    except (OSError, http.client.HTTPException) as error:
        raise ValueError(f'Could not test this voice. Check the local server. {error}') from error
    finally:
        client.close()
