"""Configure native Pi models through the isolated inference companion."""
from . import activity, runtime_context, model_providers, operation_locks
import copy
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

PROVIDERS = {'openrouter': 'OpenRouter', 'together': 'Together', 'huggingface': 'Hugging Face', 'azure': 'Azure / Foundry',
             'amazon-bedrock': 'AWS Bedrock'}
ENDPOINTS = {'openrouter': 'https://openrouter.ai/api/v1', 'together': 'https://api.together.xyz/v1',
             'huggingface': 'https://router.huggingface.co/v1'}


class ModelSelectionRejected(ValueError):
    """The installed helper rejected a selection before changing model files."""


def validate(value):
    value = dict(value)
    provider = value.get('provider')
    if provider not in PROVIDERS:
        raise ValueError(f'Unknown hosted provider {provider!r}. Choose ' + ', '.join(PROVIDERS) + '.')
    for field in ('key', 'access_key', 'secret_key', 'session_token'):
        text = value.get(field, '').strip()
        if any(c in text for c in '\r\n\0') or text.startswith(('!', '$')):
            raise ValueError('Enter a literal credential, not a command or environment reference.')
        value[field] = text
    if provider == 'azure':
        url = urlsplit(value.get('endpoint', '').strip())
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Enter the Azure HTTPS endpoint without credentials or a query string.')
        try:
            port = url.port
        except ValueError:
            raise ValueError('Invalid endpoint port.') from None
        if port not in (None, 443):
            raise ValueError('Use the Azure HTTPS endpoint on port 443.')
        value['endpoint'] = url.geturl().rstrip('/')
    if provider == 'amazon-bedrock':
        if not re.fullmatch(r'[a-z]{2}(?:-[a-z]+)+-\d+', value.get('region', '')):
            raise ValueError('Enter the AWS region, for example eu-west-1.')
        if value.get('method') not in ('bearer', 'iam'):
            raise ValueError('Choose bearer token or IAM credentials.')
        if bool(value['access_key']) != bool(value['secret_key']):
            raise ValueError('Enter both the AWS access key and secret key.')
        if value['session_token'] and not value['access_key']:
            raise ValueError('Enter all three temporary AWS credential fields together.')
    return value


def connection(value):
    """Only nonsecret routing information belongs in the host configuration."""
    value = validate(value)
    provider = value['provider']
    if provider == 'azure':
        return {'endpoint': value['endpoint']}
    if provider == 'amazon-bedrock':
        return {'region': value['region'], 'method': value['method']}
    return {}


def credential_scope(value):
    from . import inference, provider_credentials
    provider = value['provider']
    route = inference.routes({'hosted_connections': {provider: connection(value)}})[provider]
    return provider_credentials.scope(provider, route)


def destinations(connections):
    # Inference goes through its companion. Pi fetches public model metadata here.
    return [('pi.dev', 443)] if connections else []


def request(config, action, **values):
    from . import sandbox
    dev = sandbox.names(config)[0]
    info = sandbox.inspect(config, dev)
    if not info or not info.get('State', {}).get('Running'):
        raise ValueError('Start the sandbox before configuring models.')
    if action == 'select' and config.get('primary_agent') == 'opencode':
        values['opencode'] = True
    script = Path(__file__).with_name('providers').joinpath('hosted-models.mjs').read_text()
    try:
        result = subprocess.run([config['engine'], 'exec', '-i', dev,
                                 'node', '--input-type=module', '-e', script],
                                input=json.dumps({'action': action, **values}), text=True,
                                capture_output=True, timeout=65, **operation_locks.engine_child(config['name']))
    except subprocess.TimeoutExpired as error:
        raise ValueError(f'Model operation {action} in {dev} timed out after {error.timeout} seconds. '
                         + model_providers.diagnostic(error.stderr or error.stdout or '')
                         + ' Check the provider connection and retry.') from None
    if result.returncode:
        # The helper reports provider errors as JSON, while an exec startup
        # failure comes from the engine before the helper can produce a reply.
        try:
            failed = json.loads(result.stdout)
        except (ValueError, TypeError):
            failed = None
        detail = failed.get('error') if isinstance(failed, dict) else None
        failure = ModelSelectionRejected if isinstance(failed, dict) and failed.get('rejected_before_write') is True else ValueError
        raise failure(f'Model operation {action} in {dev} exited with status {result.returncode}: '
                         + (model_providers.diagnostic(str(detail) if detail else result.stderr or result.stdout)
                            or 'The container command returned no diagnostic output.')
                         + ' Check the reported cause and retry.')
    try:
        reply = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise ValueError(f'Model operation {action} in {dev} returned invalid JSON: '
                         + model_providers.diagnostic(result.stderr or result.stdout)
                         + ' Check the container logs and retry.') from None
    if not isinstance(reply, dict):
        raise ValueError(f'Model operation {action} in {dev} returned {type(reply).__name__} JSON; '
                         'the model helper must return an object. Check the container logs and retry.')
    if reply.get('error'):
        raise ValueError(reply['error'])
    return reply


@runtime_context.publish_after_save
def save(config, state, value):
    from . import inference, provider_credentials, sandbox
    value = validate(value)
    request(config, 'status')  # Check the client container before changing a connection.
    state = Path(state)
    updated = copy.deepcopy(config)
    provider = value['provider']
    saved = connection(value)
    choice = value.get('credential')
    previous = config.get('hosted_connections', {}).get(provider)
    if previous is not None and previous != saved and not any(
            (choice, value['key'], value['access_key'], value['secret_key'])):
        raise ValueError('Choose a key for the new endpoint or enter a new credential.')
    if choice and previous == saved:
        status = inference.credentials(config, state, {'status': True})
        if provider in status['configured']:
            assignment = provider_credentials.assign(config, state, provider, **choice)
            activity.record(state, 'edited')
            return {'provider': provider, 'configured': True, 'has_key': True,
                    'assignment': assignment, **saved}
    updated.setdefault('hosted_connections', {})[provider] = saved
    credentials = ({'accessKeyId':value['access_key'], 'secretAccessKey':value['secret_key'], 'sessionToken':value['session_token']}
                   if provider == 'amazon-bedrock' and value['method'] == 'iam' else {'key':value['key']})
    route = inference.routes(updated)[provider]
    first_inference = not inference.enabled(config)
    if first_inference:
        from . import image_sources
        image_sources.prepare_helper(updated, 'inference', inference.build)
    try:
        inference.up(updated, state)
        if choice:
            assignment = provider_credentials.assign(updated, state, provider, **choice)
        else:
            inference.credentials(updated, state, {'id':provider, 'origin':route['origin'], 'auth':route['auth']['type'], 'credentials':credentials})
            assignment = (inference.credentials(updated, state, {'status': True}).get('assignments', {}).get(provider)
                          if previous == saved and not value['key'] and not value['access_key'] else None)
    except Exception as failure:
        try:
            if inference.enabled(config): inference.up(config, state)
            else: inference.down(updated, remove=True)
        except Exception:
            raise ValueError('Could not configure the inference service or restore its previous connection. Start the sandbox and retry.') from failure
        raise
    # Save a recoverable connection before configuring the client; credentials stay in its companion.
    activity.save_config(state, updated)
    inference.write_connection_checks(updated, state)
    if sandbox.network_mode(updated) != 'unrestricted':
        sandbox.update_network(updated, state, (state / 'allowlist.txt').read_text(), refresh_categories=False)
    activity.record(state, 'edited')
    reply = request(updated, 'configure', provider=provider, endpoint=inference.client_url(provider,saved), region=saved.get('region',''))
    if first_inference:
        from . import container_updates
        container_updates.record_applied(updated, state, roles_updated=('inference',))
    return {**reply, **saved, 'assignment': assignment}


@runtime_context.publish_after_save
def remove(config, state, provider):
    from . import inference, sandbox
    from .sandbox_options import check_reviewer_provider
    check_reviewer_provider(config, provider)
    from . import voice_input
    from . import voice_output
    if provider == 'openrouter' and voice_output.hosted(config):
        raise ValueError('Turn off Voice output or select a local speech server before removing OpenRouter.')
    if voice_input.provider(config) == provider:
        raise ValueError('Voice input uses this provider. Choose a different speech service or turn off Voice input before removing it.')
    if inference.embedding_provider(config) == provider:
        raise ValueError('Document search uses this provider. In Settings → Document search, '
                         'choose a different provider or switch to keyword search before removing it.')
    state = Path(state)
    inference.up(config, state)
    inference.credentials(config, state, {'id':provider, 'remove':True})
    updated = copy.deepcopy(config)
    updated.get('hosted_connections', {}).pop(provider, None)
    activity.save_config(state, updated)
    if inference.enabled(updated): inference.up(updated, state)
    else: inference.down(config, remove=True)
    inference.write_connection_checks(updated, state)
    if sandbox.network_mode(updated) != 'unrestricted':
        sandbox.update_network(updated, state, (state / 'allowlist.txt').read_text(), refresh_categories=False)
    request(updated, 'remove', provider=provider)


def select(config, provider, model, deployment='', profile_id='', test=False, expected_selection=None):
    if provider == 'azure' and not deployment:
        raise ValueError('Enter the Azure deployment name for this model.')
    if profile_id:
        if any(c.isspace() for c in profile_id) or any(c in profile_id for c in '\0'):
            raise ValueError('Enter the exact Bedrock model or inference profile ID.')
        if profile_id.startswith('arn:'):
            parts = profile_id.split(':', 5)
            if len(parts) != 6 or parts[2] != 'bedrock' or parts[3] != config.get('hosted_connections', {}).get(provider, {}).get('region'):
                raise ValueError('The profile ARN must use the configured AWS region.')
    return request(config, 'test' if test else 'select', provider=provider, model=model, deployment=deployment, profile_id=profile_id,
                   **({'expectedSelection': expected_selection} if expected_selection is not None else {}))
