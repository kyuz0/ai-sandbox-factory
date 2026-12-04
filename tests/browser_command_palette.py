"""Keyboard command selection and disappearing-menu regressions for browser fixtures."""
import argparse
import json
from pathlib import Path
import time

from playwright.sync_api import Error, TimeoutError, expect, sync_playwright


SELECTED_COMMAND = """(_, label) => {
  const widget = document.querySelector('.quick-input-widget');
  const input = widget?.querySelector('input');
  const row = input && document.getElementById(input.getAttribute('aria-activedescendant'));
  const visible = node => !!node && !!node.getClientRects().length;
  const exact = visible(row) && [...row.querySelectorAll('*')].some(node =>
    visible(node) && node.textContent.trim() === label);
  return {ready: visible(widget) && visible(input) && document.activeElement === input &&
    input.value === '>' + label && row?.closest('.quick-input-widget') === widget && exact,
    selectedId: row?.id ?? null,
    visible: visible(widget), focused: document.activeElement === input,
    query: input?.value ?? null, selected: row?.textContent.trim() ?? null};
}"""


def accept_selected_command(page, scope, label, completed, *, timeout=30000):
    """Accept only the intended, focused command, or its already observed outcome."""
    deadline = time.monotonic() + timeout / 1000
    state = None
    while time.monotonic() < deadline:
        if completed():
            return
        try:
            state = scope.locator('html').evaluate(SELECTED_COMMAND, label)
            if state['ready']:
                # Recheck the selected row and focus when resolving the action,
                # since Monaco can change either after the snapshot above.
                selected = json.dumps(state['selectedId'])
                row = scope.locator(f'[id={selected}]:visible').get_by_text(label, exact=True)
                target = scope.locator('.quick-input-widget:visible').filter(has=row).locator(
                    f'input:focus[aria-activedescendant={selected}]')
                try:
                    # Bound one action attempt so disappearance does not prevent
                    # observation of an independently completed command.
                    target.press('Enter', timeout=min(250, max(1, (deadline - time.monotonic()) * 1000)))
                    return
                except TimeoutError:
                    continue
        except Error:
            if completed():
                return  # A native completion can dismiss the palette first.
            raise
        page.wait_for_timeout(25)
    raise AssertionError(f'Command {label!r} was not selected in its focused palette and its result was not observed: {state}')


HTML = """<title>Command palette fixture</title>
<div class="quick-input-widget"><input aria-activedescendant="chosen">
<div class="monaco-list-row focused" id="chosen"><span>FrostPi: Focus Chat</span></div>
<div class="monaco-list-row" id="wrong"><span>Different command</span></div></div>
<input id="other"><p id="result" hidden>Chat ready</p>
<script>
(() => {
window.accepted = 0; window.otherEnter = 0;
const input = document.querySelector('.quick-input-widget input');
input.value = '>FrostPi: Focus Chat'; input.focus();
input.onkeydown = event => { if (event.key === 'Enter') {
  window.accepted++; document.querySelector('#result').hidden = false;
  document.querySelector('.quick-input-widget').remove(); document.querySelector('#other').focus();
}};
document.querySelector('#other').onkeydown = event => {if(event.key === 'Enter')window.otherEnter++;};
})();
</script>"""


def check(output, browsers):
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        for name in browsers:
            browser = getattr(playwright, name).launch()
            page = browser.new_page(viewport={'width': 900, 'height': 500})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                page.set_content(HTML)
                assert page.title() == 'Command palette fixture'
                page.evaluate("""() => { let x = 0; function move() {
                  const row = document.querySelector('#chosen');
                  if (row) { row.style.transform = `translateX(${x += 2}px)`; requestAnimationFrame(move); }
                } requestAnimationFrame(move); }""")
                try:
                    page.get_by_text('FrostPi: Focus Chat', exact=True).click(timeout=500)
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('The moving-option control did not reproduce pointer instability')
                accept_selected_command(page, page, 'FrostPi: Focus Chat', lambda: page.locator('#result').is_visible())
                expect(page.locator('#result')).to_be_visible()
                assert page.evaluate('window.accepted === 1 && window.otherEnter === 0')
                page.screenshot(path=str(output / f'{name}-moving-command.png'))

                page.set_content(HTML)
                first = True
                def completed_during_lookup():
                    nonlocal first
                    if first:
                        first = False
                        page.evaluate("""() => {document.querySelector('.quick-input-widget').remove();
                          document.querySelector('#result').hidden = false; document.querySelector('#other').focus();}""")
                        return False  # The initial observation preceded native completion.
                    return page.locator('#result').is_visible()
                accept_selected_command(page, page, 'FrostPi: Focus Chat', completed_during_lookup)
                assert page.evaluate('window.accepted === 0 && window.otherEnter === 0')

                for change in ("document.querySelector('#other').focus()",
                               "document.querySelector('.quick-input-widget input').setAttribute('aria-activedescendant','wrong')",
                               "document.querySelector('.quick-input-widget').remove(); document.querySelector('#other').focus()"):
                    page.set_content(HTML)
                    page.evaluate(change)
                    try:
                        accept_selected_command(page, page, 'FrostPi: Focus Chat', lambda: False, timeout=500)
                    except AssertionError as error:
                        assert 'was not selected' in str(error)
                    else:
                        raise AssertionError('An unowned or incorrectly selected command was accepted')
                    assert page.evaluate('window.accepted === 0 && window.otherEnter === 0')
                # Force a change after readiness reads its row, before the
                # action resolves. This reproduces the snapshot/action gap.
                for change in (
                    "input.setAttribute('aria-activedescendant','wrong')",
                    "document.querySelector('#other').focus()",
                    "document.querySelector('.quick-input-widget').remove(); document.querySelector('#other').focus()",
                    "document.querySelector('.quick-input-widget').remove(); document.querySelector('#other').focus(); document.querySelector('#result').hidden = false",
                ):
                    page.set_content(HTML)
                    page.evaluate("""change => {
                      const input = document.querySelector('.quick-input-widget input');
                      let first = true;
                      Object.defineProperty(input, 'value', {get() {
                        if (first) { first = false; eval(change); }
                        return '>FrostPi: Focus Chat';
                      }});
                    }""", change)
                    completed = lambda: page.locator('#result').is_visible()
                    if 'hidden = false' in change:
                        accept_selected_command(page, page, 'FrostPi: Focus Chat', completed, timeout=1000)
                        expect(page.locator('#result')).to_be_visible()
                    else:
                        try:
                            accept_selected_command(page, page, 'FrostPi: Focus Chat', completed, timeout=500)
                        except AssertionError as error:
                            assert 'was not selected' in str(error)
                        else:
                            raise AssertionError('A stale readiness snapshot accepted an unrelated command')
                    assert page.evaluate('window.accepted === 0 && window.otherEnter === 0')
                # Actual callers use FrameLocator; composite selectors must
                # stay relative to its frame instead of nesting frame entries.
                page.set_content('<iframe id="editor"></iframe>')
                document = page.frames[1]
                document.set_content(HTML)
                scope = page.frame_locator('#editor')
                document.evaluate("""() => { let x = 0; function move() {
                  const row = document.querySelector('#chosen');
                  if (row) { row.style.transform = `translateX(${x += 2}px)`; requestAnimationFrame(move); }
                } requestAnimationFrame(move); }""")
                try:
                    scope.get_by_text('FrostPi: Focus Chat', exact=True).click(timeout=500)
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('The iframe control did not reproduce pointer instability')
                accept_selected_command(page, scope, 'FrostPi: Focus Chat',
                                        lambda: scope.locator('#result').is_visible())
                expect(scope.locator('#result')).to_be_visible()
                assert document.evaluate('window.accepted === 1 && window.otherEnter === 0')
                page.screenshot(path=str(output / f'{name}-iframe-command.png'))
                assert not errors, errors
                print(f'PASS {name}: moving command, native completion, lost focus, wrong selection and disappeared menu, including changes after readiness', flush=True)
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/factory-command-palette'))
    parser.add_argument('--browser', choices=('chromium', 'firefox'), nargs='+', default=['chromium', 'firefox'])
    args = parser.parse_args()
    check(args.output, args.browser)
