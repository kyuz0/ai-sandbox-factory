"""Force restored, onboarding and command-opened chat states in real browsers."""
import argparse
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError, expect, sync_playwright

from browser_frostpi_chat import chat_composer


HTML = """<style>.monaco-workbench{width:900px;height:500px}</style>
<div class="monaco-workbench"></div>
<div class="quick-input-widget" hidden><input aria-activedescendant="chosen">
<div id="chosen"><span>FrostPi: Focus Chat</span></div></div>
<div class="onboarding-actions" hidden><button>New session</button></div>
<textarea aria-label="Message Pi" hidden></textarea><input id="other">
<script>
window.commands = 0; window.sessions = 0; window.otherEnter = 0;
const widget = document.querySelector('.quick-input-widget');
const input = widget.querySelector('input');
const onboarding = document.querySelector('.onboarding-actions');
const composer = document.querySelector('textarea');
document.addEventListener('keydown', event => {
  if (event.ctrlKey && event.shiftKey && event.key.toLowerCase() === 'p') {
    event.preventDefault(); widget.hidden = false; input.focus();
  }
});
input.onkeydown = event => {if(event.key === 'Enter') {
  window.commands++; widget.hidden = true;
  document.querySelector('#other').focus();
  setTimeout(() => {onboarding.hidden = false;}, 20);
}};
onboarding.querySelector('button').onclick = () => {
  window.sessions++;
  setTimeout(() => {
    onboarding.hidden = true; composer.hidden = false; composer.focus();
  }, 150);
};
document.querySelector('#other').onkeydown = event => {
  if(event.key === 'Enter') window.otherEnter++;
};
</script>"""


def check(output, browsers):
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        for name in browsers:
            browser = getattr(playwright, name).launch()
            try:
                page = browser.new_page(viewport={'width': 1000, 'height': 700})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                for mode in ('restored', 'onboarding', 'command', 'onboarding-replaced', 'onboarding-disabled'):
                    page.set_content('<iframe id="editor" style="width:950px;height:550px"></iframe>')
                    document = page.frames[1]
                    document.set_content(HTML)
                    if mode == 'restored':
                        document.evaluate("""() => {
                          const composer = document.querySelector('textarea');
                          composer.hidden = false; composer.value = 'Retained draft';
                          document.querySelector('#other').focus();
                        }""")
                    elif mode in ('onboarding', 'onboarding-replaced', 'onboarding-disabled'):
                        document.evaluate("document.querySelector('.onboarding-actions').hidden = false")
                        if mode == 'onboarding-disabled':
                            document.evaluate("""() => {
                              const button = document.querySelector('.onboarding-actions button');
                              button.disabled = true; setTimeout(() => {button.disabled = false;}, 400);
                            }""")
                    editor = page.frame_locator('#editor')
                    if mode == 'onboarding-replaced':
                        # Force the lookup/dispatch gap in the actual helper.
                        # Its action fails, but restoration publishes a composer.
                        original_click = Locator.click
                        def replaced_onboarding(control, **kwargs):
                            if kwargs.get('trial'):
                                return original_click(control, **kwargs)
                            document.evaluate("""() => {
                              document.querySelector('.onboarding-actions').remove();
                              document.querySelector('textarea').hidden = false;
                            }""")
                            raise TimeoutError('Synthetic onboarding replaced before dispatch')
                        with patch.object(Locator, 'click', replaced_onboarding):
                            field = chat_composer(page, editor, timeout=5000)
                    else:
                        field = chat_composer(page, editor, timeout=5000)
                    expect(field).to_be_visible()
                    expect(field).to_be_focused()
                    expect(field).to_have_value('Retained draft' if mode == 'restored' else '')
                    assert document.evaluate('window.commands') == (1 if mode == 'command' else 0)
                    assert document.evaluate('window.sessions') == (0 if mode in ('restored', 'onboarding-replaced') else 1)
                    assert document.evaluate('window.otherEnter') == 0
                    page.screenshot(path=str(output / f'{name}-{mode}.png'))
                assert not errors, errors
                print(f'PASS {name}: retained draft, visible onboarding and command-to-onboarding-to-focused-composer', flush=True)
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/factory-chat-startup'))
    parser.add_argument('--browser', choices=('chromium', 'firefox'), nargs='+', default=['chromium', 'firefox'])
    args = parser.parse_args()
    check(args.output, args.browser)
