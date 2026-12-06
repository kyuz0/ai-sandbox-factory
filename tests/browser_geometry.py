"""Current browser geometry for coordinate assertions, including child frames."""
import time


def visible_box(locator, *, timeout=30000):
    from playwright.sync_api import TimeoutError as GeometryTimeout
    deadline = time.monotonic() + timeout / 1000
    last = None
    failure = None
    while time.monotonic() < deadline:
        try:
            last = locator.bounding_box(timeout=max(1, (deadline - time.monotonic()) * 1000))
        except GeometryTimeout as error:
            failure = error
            break
        if last and last['width'] > 0 and last['height'] > 0:
            return last
        locator.page.wait_for_timeout(max(0, min(25, (deadline - time.monotonic()) * 1000)))
    raise AssertionError(f'No current visible rectangle for {locator} within {timeout}ms; '
                         f'last rectangle: {last!r}; measurement error: {failure}') from failure


async def visible_box_async(locator, *, timeout=30000):
    from playwright.async_api import TimeoutError as GeometryTimeout
    deadline = time.monotonic() + timeout / 1000
    last = None
    failure = None
    while time.monotonic() < deadline:
        try:
            last = await locator.bounding_box(timeout=max(1, (deadline - time.monotonic()) * 1000))
        except GeometryTimeout as error:
            failure = error
            break
        if last and last['width'] > 0 and last['height'] > 0:
            return last
        await locator.page.wait_for_timeout(max(0, min(25, (deadline - time.monotonic()) * 1000)))
    raise AssertionError(f'No current visible rectangle for {locator} within {timeout}ms; '
                         f'last rectangle: {last!r}; measurement error: {failure}') from failure


HIT_TARGET = 'p => document.elementFromPoint(p.x + 12, p.y + 14)?.id'


def exposed_editor_box(page, locator, *, timeout=120000):
    box = visible_box(locator, timeout=timeout)
    hit = page.evaluate(HIT_TARGET, box)
    assert hit == 'editor', f'Editor control is covered at {box}: host hit target {hit!r}'
    return box


VISIBLE_BOXES = """selectors => Object.fromEntries(selectors.map(selector => {
  const nodes = document.querySelectorAll(selector);
  if (nodes.length > 1) throw new Error(`Optional control ${selector} matched ${nodes.length} elements; expected at most one`);
  const node = nodes[0];
  if (!node || !node.getClientRects().length) return [selector, null];
  const style = getComputedStyle(node), box = node.getBoundingClientRect();
  if (style.visibility === 'hidden' || style.visibility === 'collapse' || !box.width || !box.height)
    return [selector, null];
  return [selector, {x: box.x, y: box.y, width: box.width, height: box.height}];
}))"""


async def optional_boxes(page, selectors):
    """Read optional host-page controls in one DOM snapshot, without waiting."""
    return await page.evaluate(VISIBLE_BOXES, selectors)


def check(output):
    """Force the visibility/measurement race in a real cross-origin iframe."""
    import asyncio
    import json
    from contextlib import ExitStack
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from unittest.mock import patch
    from playwright.sync_api import sync_playwright, TimeoutError as SyncTimeout
    from playwright.async_api import async_playwright, TimeoutError as AsyncTimeout, Error as AsyncError

    child = b'''<style>body{margin:0}button{position:absolute;left:20px;top:20px;width:120px;height:32px}</style>
    <button id="centre" onclick="document.querySelector('#quick').hidden=false">Command centre</button>
    <input id="quick" hidden>'''

    def serve(content, stack):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = Thread(target=server.serve_forever)
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    hide = 'node => node.hidden = true'
    replace = """node => {
      const next = node.cloneNode(true); next.hidden = false;
      next.style.left = '180px'; next.style.top = '100px';
      next.dataset.generation = 'replacement'; node.replaceWith(next);
    }"""
    cover = """box => Object.assign(document.querySelector('#cover').style, {
      display: 'block', left: box.x+'px', top: box.y+'px', width: box.width+'px', height: box.height+'px'
    })"""
    receipts = []
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        child_url = serve(child, stack)
        host = serve(f'''<style>body{{margin:0}}iframe{{position:absolute;left:40px;top:50px;width:700px;height:350px;border:0}}
        #cover{{display:none;position:absolute;z-index:10;background:red}}</style>
        <iframe id="editor" src="{child_url}"></iframe><div id="cover"></div><button id="optional">Optional</button>'''.encode(), stack)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={'width': 900, 'height': 600})
                page.goto(host)
                centre = page.frame_locator('#editor').locator('#centre')
                before = visible_box(centre)
                read = centre.bounding_box
                missing = []

                def first_missing(**kwargs):
                    if not missing:
                        centre.evaluate(hide)
                        box = read(**kwargs)
                        assert box is None
                        missing.append(box)
                        centre.evaluate(replace)
                        return box
                    return read(**kwargs)

                with patch.object(centre, 'bounding_box', side_effect=first_missing):
                    box = exposed_editor_box(page, centre)
                assert box['x'] == 220 and box['y'] == 150 and box != before, box
                centre.click(position={'x': 12, 'y': 14})
                assert page.frame_locator('#editor').locator('#quick').is_visible()
                page.evaluate(cover, box)
                try:
                    exposed_editor_box(page, centre)
                except AssertionError as error:
                    assert "'cover'" in str(error), error
                else:
                    raise AssertionError('A host overlay was accepted as an exposed editor')
                centre.evaluate(hide)
                try:
                    visible_box(centre, timeout=200)
                except AssertionError as error:
                    assert '#centre' in str(error) and 'last rectangle: None' in str(error), error
                else:
                    raise AssertionError('A permanently hidden control was accepted')
                try:
                    visible_box(page.locator('#absent-required'), timeout=200)
                except AssertionError as error:
                    assert '#absent-required' in str(error) and isinstance(error.__cause__, SyncTimeout), error
                else:
                    raise AssertionError('An absent required control was accepted')
                receipts.append('sync: missing rectangle, relocated replacement, positioned click, host occlusion, hidden control and SDK timeout diagnostic')
            finally:
                browser.close()

        async def asynchronous():
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    page = await browser.new_page(viewport={'width': 900, 'height': 600})
                    await page.goto(host)
                    centre = page.frame_locator('#editor').locator('#centre')
                    before = await visible_box_async(centre)
                    read = centre.bounding_box
                    missing = []

                    async def first_missing(**kwargs):
                        if not missing:
                            await centre.evaluate(hide)
                            box = await read(**kwargs)
                            assert box is None
                            missing.append(box)
                            await centre.evaluate(replace)
                            return box
                        return await read(**kwargs)

                    with patch.object(centre, 'bounding_box', side_effect=first_missing):
                        box = await visible_box_async(centre)
                    assert box['x'] == 220 and box['y'] == 150 and box != before, box
                    assert await page.evaluate(HIT_TARGET, box) == 'editor'
                    await centre.click(position={'x': 12, 'y': 14})
                    assert await page.frame_locator('#editor').locator('#quick').is_visible()
                    boxes = await optional_boxes(page, ['#optional', '#absent'])
                    assert boxes['#optional']['width'] > 0 and boxes['#absent'] is None
                    await page.locator('#optional').evaluate("node => node.style.visibility = 'hidden'")
                    assert (await optional_boxes(page, ['#optional']))['#optional'] is None
                    await page.locator('#optional').evaluate("node => { const next = node.cloneNode(true); next.style.visibility = 'visible'; node.after(next); }")
                    try:
                        await optional_boxes(page, ['#optional'])
                    except AsyncError as error:
                        assert '#optional' in str(error) and 'matched 2 elements' in str(error), error
                    else:
                        raise AssertionError('Duplicate optional controls were accepted')
                    await page.locator('#optional').last.evaluate('node => node.remove()')
                    await page.locator('#optional').evaluate('node => node.remove()')
                    assert (await optional_boxes(page, ['#optional']))['#optional'] is None
                    await centre.evaluate(hide)
                    try:
                        await visible_box_async(centre, timeout=200)
                    except AssertionError as error:
                        assert '#centre' in str(error), error
                    else:
                        raise AssertionError('A permanently hidden async control was accepted')
                    try:
                        await visible_box_async(page.locator('#absent-required'), timeout=200)
                    except AssertionError as error:
                        assert '#absent-required' in str(error) and isinstance(error.__cause__, AsyncTimeout), error
                    else:
                        raise AssertionError('An absent async required control was accepted')
                    receipts.append('async: missing rectangle, relocated replacement, positioned click, optional hiding/removal, duplicate rejection, hidden control and SDK timeout diagnostic')
                finally:
                    await browser.close()

        asyncio.run(asynchronous())
    (output / 'result.json').write_text(json.dumps({'checks': receipts}, indent=2) + '\n')
    for receipt in receipts:
        print('PASS', receipt, flush=True)


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    check(parser.parse_args().output)
