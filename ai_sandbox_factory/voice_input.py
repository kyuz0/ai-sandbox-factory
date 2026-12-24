"""Speech configuration and read-only discovery; chat model settings stay separate."""
import http.client
import ipaddress
import json
import re
from urllib.parse import urlsplit, urlunsplit

DEFAULTS = {'voice_input': False, 'voice_input_source': 'local', 'voice_input_port': '',
            'voice_input_url': '', 'voice_input_model': '', 'voice_input_language': ''}
SOURCES = (('Local speech server', 'local'), ('OpenRouter', 'openrouter'),
           ('Hugging Face', 'huggingface'), ('Manual endpoint', 'custom'))
ENDPOINTS = {'openrouter': 'https://openrouter.ai/api/v1', 'huggingface': 'https://router.huggingface.co/v1'}


def title(selected):
    return 'Voice input · ' + ('On' if selected.get('voice_input') else 'Off')


def endpoint(value):
    try:
        url = urlsplit(value)
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password
                or url.query or url.fragment or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError()
        url.port
        try:
            address = ipaddress.ip_address(url.hostname)
        except ValueError:
            address = None
        if address and (address.is_loopback or address.is_unspecified) and str(address) != '127.0.0.1':
            raise ValueError('unsupported-loopback')
        if (url.path and (not re.fullmatch(r'(?:/[A-Za-z0-9._~-]+)*/?', url.path)
                          or '..' in url.path or any(part == '.' for part in url.path.split('/')))):
            raise ValueError('unsupported-path')
        if url.scheme == 'https' and url.hostname in ('localhost', '127.0.0.1', 'local-model.internal'):
            raise ValueError('https-loopback')
    except ValueError as error:
        if str(error) == 'unsupported-path':
            raise ValueError('Voice input: use a fixed API base path with ordinary URL segments, for example /speech/v1.0. Encoded separators and dot segments cannot be routed safely.') from None
        if str(error) == 'unsupported-loopback':
            raise ValueError('Voice input: this loopback or listening address refers to the container. Use http://localhost:PORT or the Local speech server option for the host gateway.') from None
        if str(error) == 'https-loopback':
            raise ValueError('Voice input: the local model gateway supports HTTP loopback servers. Use the Local speech server option, or an HTTPS hostname reachable from the inference container.') from None
        raise ValueError('Voice input: use an HTTP or HTTPS API base URL without credentials, a query or a fragment.') from None
    return value.rstrip('/')


def settings(value):
    result = {key: value.get(key, default) for key, default in DEFAULTS.items()}
    if type(result['voice_input']) is not bool:
        raise ValueError('Enable voice input must be true or false.')
    for key in set(DEFAULTS) - {'voice_input'}:
        if not isinstance(result[key], (str, int)) or isinstance(result[key], bool):
            raise ValueError(f'{key} must be text.')
        result[key] = str(result[key]).strip()
    source = result['voice_input_source']
    if source not in dict((value, label) for label, value in SOURCES):
        raise ValueError('Voice input: choose Local speech server, OpenRouter, Hugging Face or Manual endpoint.')
    if result['voice_input']:
        if source == 'local':
            port = result['voice_input_port']
            if not re.fullmatch(r'\d+', port) or not 1 <= int(port) <= 65535:
                raise ValueError('Voice input: enter a speech-to-text server port from 1 to 65535.')
        if source == 'custom':
            result['voice_input_url'] = endpoint(result['voice_input_url'])
        if not result['voice_input_model']:
            raise ValueError('Voice input: enter the speech-to-text model ID advertised by your server.')
    if any(ord(char) < 32 or ord(char) == 127 for key in ('voice_input_model', 'voice_input_language') for char in result[key]):
        raise ValueError('Voice input model and language cannot contain control characters.')
    return result


def selected(config):
    value = settings(config.get('options', {}))
    return value if config.get('primary_agent', 'pi') in ('pi', 'hermes') and value['voice_input'] else None


def port(config):
    value = selected(config)
    if not value:
        return None
    if value['voice_input_source'] == 'local':
        return int(value['voice_input_port'])
    if value['voice_input_source'] == 'custom':
        url = urlsplit(value['voice_input_url'])
        if url.hostname in ('localhost', '127.0.0.1', 'local-model.internal'):
            return url.port or (443 if url.scheme == 'https' else 80)
    return None


def target(config):
    value = selected(config)
    if not value:
        return None, None
    source = value['voice_input_source']
    if source == 'local':
        number = int(value['voice_input_port'])
        return f'http://local-model.internal:{number}/v1', f'local-{number}'
    if source in ENDPOINTS:
        connections = {**config.get('hosted_connections', {}), **config.get('_hosted_changes', {})}
        if source not in connections:
            raise ValueError(f'Voice input uses {dict((value, label) for label, value in SOURCES)[source]}. Connect it in Model providers or choose a different speech service.')
        return ENDPOINTS[source], source
    url = urlsplit(value['voice_input_url'])
    if url.hostname in ('localhost', '127.0.0.1'):
        url = url._replace(netloc=f'local-model.internal:{url.port or (443 if url.scheme == "https" else 80)}')
    return urlunsplit(url), 'voice-custom'


def provider(config):
    value = selected(config)
    return value['voice_input_source'] if value and value['voice_input_source'] in ENDPOINTS else None


def ports(config):
    from . import voice_output
    return {p for p in (port(config), voice_output.port(config)) if p}


def allowlist(config, text, previous=None):
    """Keep a shared local destination until its last consumer is removed."""
    from .sandbox import local_model_ports, parse_rules
    current = ports(config)
    chat = set(local_model_ports(config['local_model_ports'])) if config.get('local_model_ports') else set()
    removed = {('local-model.internal', p) for p in ports(previous or {}) - current - chat}
    if removed:
        text = '\n'.join(line for line in text.splitlines() if not removed.intersection(parse_rules(line))) + '\n'
    rules = set(parse_rules(text))
    for number in sorted(current):
        if ('local-model.internal', number) not in rules:
            text = text.rstrip() + f'\nlocal-model.internal:{number}\n'
    return text


def companion_endpoint(config):
    from .inference import PORT
    base, name = target(config)
    return f'http://127.0.0.1:{PORT}/r/{name}{urlsplit(base).path}' if base else ''


def editor_settings(config):
    base, _ = target(config)
    value = settings(config.get('options', {}))
    return {'frostpi.voiceInput.provider': 'custom',
            'frostpi.voiceInput.endpoint': companion_endpoint(config),
            'frostpi.voiceInput.model': value['voice_input_model'] if base else '',
            'frostpi.voiceInput.language': value['voice_input_language'] if base else ''}


def _get(url):
    """One public catalogue request; never read keys or follow redirects."""
    parsed = urlsplit(url)
    client = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    connection = client(parsed.hostname, parsed.port, timeout=20)
    try:
        connection.request('GET', parsed.path + ('?' + parsed.query if parsed.query else ''))
        response = connection.getresponse()
        if response.status != 200:
            # Match the gateway's diagnostic prefix, rather than rendering an unbounded error page.
            data = response.read(65537)
            body = data[:65536].decode(errors='replace')
            if len(data) > 65536:
                body += ' [diagnostic truncated after 65536 bytes]'
            raise ValueError(f'Speech model discovery at {url} returned HTTP {response.status}: {body}. Enter a model ID manually or retry.')
        payload = response.read(8 * 1024 * 1024 + 1)
        if len(payload) > 8 * 1024 * 1024:
            raise ValueError('Speech catalogue exceeds 8 MiB. Enter the ID manually.')
        body = payload.decode(errors='replace')
        try:
            return json.loads(body), response.getheader('Link', '')
        except ValueError:
            raise ValueError(f'Speech model discovery at {url} returned invalid JSON. Enter a model ID manually or check the service.') from None
    except (OSError, http.client.HTTPException) as error:
        raise ValueError(f'Speech model discovery at {url} could not connect: {error}. Check the address or enter a model ID manually.') from error
    finally:
        connection.close()


def qwen_asr(model):
    return bool(re.search(r'(?:^|/)qwen3-asr(?:$|[-_.])', model, re.I))


def catalogue(source, *, port='', url=''):
    """Only explicit speech capability is selectable; unknown servers allow manual IDs."""
    if source == 'local':
        if not re.fullmatch(r'\d+', str(port)) or not 1 <= int(port) <= 65535:
            raise ValueError('Voice input: enter a speech-to-text server port from 1 to 65535.')
        address = f'http://127.0.0.1:{int(port)}/v1/models'
    elif source == 'openrouter':
        address = ENDPOINTS[source] + '/models?output_modalities=transcription'
    elif source == 'huggingface':
        address = 'https://huggingface.co/api/models?pipeline_tag=automatic-speech-recognition&inference=warm&expand[]=inferenceProviderMapping&limit=100'
    elif source == 'custom':
        address = endpoint(url) + '/models'
    else:
        raise ValueError('Choose a speech service before finding models.')
    found, visited = set(), set()
    while address:
        if address in visited:
            raise ValueError('Speech discovery received a repeated pagination link. Enter a model ID manually or retry.')
        visited.add(address)
        data, link = _get(address)
        rows = data if source == 'huggingface' else data.get('data') if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError('Speech discovery returned no model list. Enter a model ID manually or check the service.')
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'].strip():
                continue
            capabilities = row.get('capabilities')
            capabilities = capabilities if isinstance(capabilities, dict) else {}
            architecture = row.get('architecture')
            outputs = architecture.get('output_modalities') if isinstance(architecture, dict) else []
            outputs = outputs if isinstance(outputs, list) else []
            if source == 'huggingface':
                mapping = row.get('inferenceProviderMapping')
                mapping = mapping if isinstance(mapping, list) else []
                supported = any(isinstance(item, dict) and item.get('task') == 'automatic-speech-recognition'
                                and item.get('status') == 'live' for item in mapping)
            elif source == 'openrouter':
                supported = 'transcription' in outputs
            else:
                supported = row.get('capability') == 'audio_asr' or capabilities.get('audio_asr') is True or capabilities.get('transcription') is True or 'transcription' in outputs
                if (isinstance(architecture, dict) and isinstance(architecture.get('input_modalities'), list)
                        and 'audio' in architecture['input_modalities']
                        and outputs == ['text'] and qwen_asr(row['id'])):
                    supported = True
            if supported:
                found.add(row['id'])
        match = re.search(r'<([^>]+)>;\s*rel="next"', link) if source == 'huggingface' else None
        address = match[1] if match else ''
        if address and (urlsplit(address).scheme != 'https' or urlsplit(address).netloc != 'huggingface.co' or urlsplit(address).path != '/api/models'):
            raise ValueError('Speech discovery received an unexpected pagination destination. Enter a model ID manually.')
    return sorted(found)
