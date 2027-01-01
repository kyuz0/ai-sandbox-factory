"""Hermes web provider for keys kept in Factory's credential companion."""
import json
from pathlib import Path

import httpx
from agent.web_search_provider import WebSearchProvider
from plugins.web.keyless_mcp import KeylessMCPError, exa_extract_keyless, exa_search_keyless
from plugins.web._common import document, extract_fail, page_error, search_fail, search_ok, web_hit

RUNTIME = Path('/opt/pi-security/config')


def settings():
    return json.loads((RUNTIME / 'web-providers.json').read_text())


def providers(config=None):
    config = config or settings()
    if not config['enabled']:
        return []
    order = ('searxng', 'exa', 'brave', 'tavily') if config['mode'] == 'auto' else config['mode'].split(',')
    result = []
    for name in order:
        row = config['providers'].get(name)
        if not row:
            continue
        if name == 'searxng' and row.get('endpoint'):
            result.append(name)
        elif name == 'exa':
            result.append('exa' if row['has_key'] else 'exa-free')
        elif name in ('brave', 'tavily') and row['has_key']:
            result.append(name)
    return result


def extraction_providers():
    return [name for name in providers() if name in ('exa-free', 'exa', 'tavily')]


def searxng(endpoint, query, limit):
    # Keep the HTTP status for fallback decisions. The upstream convenience
    # wrapper converts errors to strings and missing results to an empty list.
    response = httpx.get(endpoint.rstrip('/') + '/search', params={'q': query, 'format': 'json'},
                         headers={'Accept': 'application/json'}, timeout=15, follow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get('results'), list):
        raise ValueError('Missing SearXNG results')
    hits = [web_hit(row['url'], row.get('title') or row['url'], row.get('content') or '', i)
            for i, row in enumerate(data['results'], 1)
            if isinstance(row, dict) and isinstance(row.get('url'), str)
            and row['url'].startswith(('http://', 'https://'))][:limit]
    if not hits and (data['results'] or data.get('unresponsive_engines')):
        raise ValueError('Invalid SearXNG results')
    result = search_ok(hits)
    if data.get('unresponsive_engines'):
        result['warning'] = 'Some search engines did not respond. Coverage is incomplete.'
    return result


def request(name, operation, body):
    response = httpx.post(f'http://127.0.0.1:19431/r/search-{name}/{operation}',
                          json=body, timeout=30, trust_env=False)
    response.raise_for_status()
    data = response.json()
    if name == 'brave':
        web = data.get('web') if isinstance(data, dict) else None
        return web.get('results', []) if isinstance(web, dict) else []
    return data['results']


class Search(WebSearchProvider):
    name = 'factory'
    display_name = 'Factory Web Search'

    def is_available(self):
        return bool(providers())

    def supports_extract(self):
        return (json.loads((RUNTIME / 'hermes.json').read_text())['read_pages']
                and bool(extraction_providers()))

    def search(self, query, limit=5):
        config = settings()
        automatic = config['mode'] == 'auto'
        failure = 'Search failed. Check the selected providers and API keys in Factory.'
        for name in providers(config):
            try:
                if name == 'searxng':
                    result = searxng(config['providers'][name]['endpoint'], query, limit)
                    return {**result, 'provider': name}
                if name == 'exa-free':
                    hits = exa_search_keyless(query, limit).get('data', {}).get('web', [])
                elif name == 'brave':
                    payload = {'q': query, 'count': min(20, max(1, limit)), 'text_decorations': False}
                    rows = request(name, 'res/v1/web/search', payload)
                    hits = [web_hit(row['url'], row.get('title') or '', row.get('description') or '', i)
                            for i, row in enumerate(rows, 1) if isinstance(row, dict) and row.get('url')]
                else:
                    payload = ({'query': query, 'numResults': limit, 'contents': {'highlights': True}}
                               if name == 'exa' else {'query': query, 'max_results': limit})
                    hits = [web_hit(row['url'], row.get('title') or '',
                                    ' '.join(row.get('highlights') or []) or row.get('content', ''), i)
                            for i, row in enumerate(request(name, 'search', payload), 1)
                            if isinstance(row, dict) and row.get('url')]
                if hits or ',' in config['mode']:
                    return {**search_ok(hits), 'provider': name}
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                failure = f'{name} returned HTTP {status}.'
                if name == 'searxng' and status == 403:
                    return search_fail('SearXNG denied the search. Check JSON access and the sandbox network rules.')
                if status not in (402, 408, 429) and status < 500 and (not automatic or name == 'searxng'):
                    return search_fail(failure)
            except (httpx.HTTPError, KeylessMCPError, OSError, KeyError, TypeError, ValueError):
                failure = ('Check the SearXNG server URL and enable JSON results.' if name == 'searxng'
                           else f'Search failed with {name}.')
        return search_fail(failure)

    def extract(self, urls, **kwargs):
        if not self.supports_extract():
            return extract_fail(urls, 'Enable page reading in Factory.')
        found = {}
        for name in extraction_providers():
            missing = [url for url in urls if url not in found]
            if not missing:
                break
            try:
                if name == 'exa-free':
                    rows = exa_extract_keyless(missing)
                elif name == 'exa':
                    rows = request(name, 'contents', {'ids': missing, 'text': True})
                else:
                    rows = request(name, 'extract', {'urls': missing})
                for row in rows:
                    text = row.get('text') or row.get('raw_content') or row.get('content')
                    url = row.get('id') or row.get('url')
                    if text and url:
                        original = next((u for u in missing if u.rstrip('/') == url.rstrip('/')), None)
                        if original:
                            found[original] = document(original, row.get('title') or '', text)
            except (httpx.HTTPError, KeylessMCPError, OSError, KeyError, TypeError, ValueError):
                continue
        return [found.get(url) or page_error(url, 'Page unavailable.') for url in urls]
