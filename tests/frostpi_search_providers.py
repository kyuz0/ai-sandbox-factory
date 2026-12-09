"""Search fallback and provider restrictions through the shipped FrostPi webview."""
import json
import time

from playwright.sync_api import expect


def prepare(inside, *, only=False):
    inside('python3', '-c', '''import json,sys
from pathlib import Path
path = Path('/home/node/.pi/agent/web-search.json')
value = json.loads(path.read_text())
value.pop('searchProvider', None)
value.pop('searchRouting', None)
value.update(provider='searxng' if json.loads(sys.argv[1]) == ['searxng'] else 'auto', searxngBaseUrl='http://127.0.0.1:19382',
             exaBaseUrl='http://127.0.0.1:19382/exa', exaApiKey='synthetic-exa-only',
             webSearch={'allowedProviders': json.loads(sys.argv[1])})
path.write_text(json.dumps(value))
''', json.dumps(['searxng'] if only else ['searxng', 'exa']))


def check(page, frame, send, inside, output):
    send('Factory search providers FALLBACK')
    expect(frame.get_by_text('SEARCH PROVIDERS FALLBACK VERIFIED', exact=True)).to_be_visible(timeout=30000)
    before = inside('cat', '/tmp/fixture.log')
    assert before.count('PROVIDER SEARCH SEARXNG') == 1, before
    assert before.count('PROVIDER SEARCH EXA') == 1, before
    prepare(inside, only=True)
    # A new process must load the changed provider restriction before the next prompt.
    def processes():
        return {line.split()[0] for line in inside('ps', '-eo', 'pid,comm,args').splitlines()
                if len(line.split()) > 2 and (line.split()[1] == 'pi' or '--mode rpc' in line)}
    previous = processes()
    frame.get_by_role('button', name='Session actions', exact=True).click()
    frame.locator('.session-menu button').filter(has_text='Restart Pi process').click()
    deadline = time.monotonic() + 45
    while processes() == previous:
        assert time.monotonic() < deadline, 'Pi did not restart to load the provider restriction'
        page.wait_for_timeout(100)
    expect(frame.locator('button.session-heading .status-dot')).to_have_attribute('aria-label', 'ready', timeout=45000)
    send('Factory search providers ONLY')
    expect(frame.get_by_text('SEARCH PROVIDERS ONLY VERIFIED', exact=True)).to_be_visible(timeout=30000)
    trace = inside('cat', '/tmp/fixture.log')
    assert trace.count('PROVIDER SEARCH SEARXNG') == 2, trace
    assert trace.count('PROVIDER SEARCH EXA') == 1, 'Only-provider failure or explicit override contacted Exa'
    page.screenshot(path=str(output / 'search-provider-restrictions.png'))
    print('PASS FrostPi: failed SearXNG falls back to synthetic Exa; Only SearXNG preserves failure and rejects an Exa override without contacting it.', flush=True)
