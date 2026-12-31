"""Hermes web provider for keys kept in Factory's credential companion."""
import json
from pathlib import Path

import httpx
from agent.web_search_provider import WebSearchProvider
from plugins.web.keyless_mcp import KeylessMCPError, exa_extract_keyless, exa_search_keyless
from plugins.web._common import document, extract_fail, page_error, search_fail, search_ok, web_hit

RUNTIME = Path('/opt/pi-security/config')


def providers():
    config = json.loads((RUNTIME / 'web-providers.json').read_text())
    if not config['enabled']:
        return []
    return [name if config['providers'][name]['has_key'] else 'exa-free'
            for name in ('exa', 'brave', 'tavily')
            if config['mode'] in ('auto', name) and name in config['providers']
            and (name == 'exa' or config['providers'][name]['has_key'])]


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
                and any(name != 'brave' for name in providers()))

    def search(self, query, limit=5):
        for name in providers():
            try:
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
                if hits:
                    return search_ok(hits)
            except (httpx.HTTPError, KeylessMCPError, OSError, KeyError, TypeError, ValueError):
                continue
        return search_fail('Search failed. Check the selected providers and API keys in Factory.')

    def extract(self, urls, **kwargs):
        if not self.supports_extract():
            return extract_fail(urls, 'Enable page reading in Factory.')
        found = {}
        for name in providers():
            if name == 'brave':
                continue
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
