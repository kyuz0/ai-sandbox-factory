#!/usr/bin/python3 -I
"""Translate the Factory model catalogue into OpenCode v2 configuration."""
import json
import os
from pathlib import Path
import sys

CONFIG = Path('/opt/pi-security/config')
PACKAGES = {'chat_completions': '@ai-sdk/openai-compatible',
            'anthropic_messages': '@ai-sdk/anthropic', 'responses': '@ai-sdk/openai'}


def configuration(runtime, settings, providers):
    catalogue = {}
    default = None
    for name, row in providers.items():
        url = row.get('baseUrl', '')
        protocol = runtime.get('endpoints', {}).get(url)
        if '/' in name or protocol not in PACKAGES or not url.startswith('http://127.0.0.1:19431/r/'):
            continue
        models = {}
        for entry in row.get('models', []):
            identifier = entry.get('id')
            if not identifier:
                continue
            limits = {key: entry[field] for key, field in [('context', 'contextWindow'), ('output', 'maxTokens')]
                      if type(entry.get(field)) is int and entry[field] > 0}
            models[identifier] = {'name': entry.get('name') or identifier, **({'limit': limits} if limits else {}),
                                  'capabilities': {'tools': True}}
        if not models:
            continue
        provider = 'factory-' + name
        # The Anthropic SDK appends /messages. Factory routes expose /v1/messages.
        if protocol == 'anthropic_messages':
            url += '/v1'
        catalogue[provider] = {'name': name, 'package': PACKAGES[protocol],
                               'settings': {'baseURL': url, 'apiKey': 'not-needed'}, 'models': models}
        if name == settings.get('defaultProvider') and settings.get('defaultModel') in models:
            default = provider + '/' + settings['defaultModel']
    config = {
        'plugins': ['/opt/opencode/tool-ids'],
        'providers': catalogue, 'share': 'disabled', 'update': 'disable',
        'instructions': [str(CONFIG / 'sandbox-context.md')],
        'permissions': [{'action': action, 'resource': '*', 'effect': 'ask'}
                        for action in ('shell', 'external_directory')],
        # Global rules override the built-in Plan and Explore edit denials.
        'agents': {agent: {'permissions': [{'action': 'edit', 'resource': '*', 'effect': 'ask'}]}
                   for agent in ('build', 'general')},
    }
    if endpoint := runtime.get('searxng_url'):
        config['plugins'].append({'package': '/opt/opencode/searxng', 'options': {'endpoint': endpoint}})
        config['websearch'] = {'provider': 'searxng'}
    skills = [path for path in settings.get('skills', [])
              if isinstance(path, str) and path.startswith('/opt/extra-skills/')]
    if skills:
        config['skills'] = skills
    if catalogue:
        first = next(iter(catalogue))
        config['model'] = default or first + '/' + next(iter(catalogue[first]['models']))
    config['mcp'] = {'servers': {'factory': {'type': 'local', 'codemode': False,
                     'command': ['node', '/opt/opencode/worker-tools.mjs']}}}
    return config


def encode(config):
    # OpenCode expands these placeholders before parsing JSON. Model metadata is data.
    return json.dumps(config).replace('{env:', r'\u007benv:').replace('{file:', r'\u007bfile:')


def main():
    def read(path):
        return json.loads(path.read_text()) if path.is_file() else {}

    agent = Path('/home/node/.pi/agent')
    runtime = read(CONFIG / 'opencode.json')
    config = configuration(runtime, read(agent / 'settings.json'), read(agent / 'models.json').get('providers', {}))
    os.environ.update(OPENCODE_CONFIG_CONTENT=encode(config), OPENCODE_DISABLE_MODELS_FETCH='1',
                      OPENCODE_DISABLE_AUTOUPDATE='1', OPENCODE_DISABLE_FREE_MODELS='1')
    binary = '/opt/opencode/opencode'
    os.execv(binary, [binary, *(sys.argv[1:] or ['--standalone'])])


if __name__ == '__main__':
    main()
