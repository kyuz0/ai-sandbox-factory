"""Force restored, onboarding and command-opened chat states in real browsers."""
import argparse
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import Locator, TimeoutError, expect, sync_playwright

from browser_frostpi_chat import chat_composer, new_session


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

NEW_SESSION = '''<button aria-label="New or resume session" onclick="document.querySelector('#launcher').hidden=false">New</button>
<div id="launcher" hidden><button onclick="start()">New session Start a clean Pi conversation</button></div>
<button class="session-heading"><span class="session-title">Previous chat</span><span class="status-dot" aria-label="ready"></span></button>
<article>Previous reply</article><div contenteditable="true" role="textbox" aria-label="Message Pi"><span id="draft">Previous draft</span><span class="cm-placeholder" hidden>Ask Pi about this workspace…</span></div>
<button aria-label="Send to Pi">Send</button>
<script>
window.sessions = 0; window.ready = false;
function start() {
  window.sessions++;
  document.querySelector('#launcher').hidden = true;
  document.querySelector('.session-title').textContent = 'New session';
  document.querySelector('.status-dot').setAttribute('aria-label', window.phase);
  const clear = () => {
    document.querySelector('article')?.remove();
    document.querySelector('#draft')?.remove();
    document.querySelector('.cm-placeholder').hidden = false;
  };
  if (window.phase === 'starting') clear();
  setTimeout(() => {
    clear();
    document.querySelector('.status-dot').setAttribute('aria-label', 'ready');
    window.ready = true;
  }, 400);
}
</script>'''


def check(output, browsers):
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        for name in browsers:
            browser = getattr(playwright, name).launch()
            try:
                page = browser.new_page(viewport={'width': 1000, 'height': 700})
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                for mode in ('restored', 'onboarding', 'command', 'onboarding-replaced', 'onboarding-disabled', 'narrow'):
                    page.set_content('<iframe id="editor" style="width:950px;height:550px"></iframe>')
                    document = page.frames[1]
                    document.set_content(HTML)
                    if mode == 'narrow':
                        document.evaluate("""() => {
                          onboarding.className = 'onboarding-view';
                          const launcher = document.createElement('div');
                          launcher.className = 'session-launcher';
                          const button = onboarding.querySelector('button');
                          button.textContent = 'New';
                          button.setAttribute('aria-label', 'New session');
                          launcher.append(button);
                          launcher.insertAdjacentHTML('afterbegin', '<button aria-label="Temporary session">New</button>');
                          onboarding.append(launcher);
                          onboarding.hidden = false;
                        }""")
                    elif mode == 'restored':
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
                for phase in ('stopped', 'queued', 'starting'):
                    document.set_content(NEW_SESSION)
                    document.evaluate('phase => window.phase = phase', phase)
                    new_session(document)
                    assert document.evaluate('window.ready') is True
                    assert document.evaluate('window.sessions') == 1
                assert not errors, errors
                print(f'PASS {name}: retained draft, onboarding, focused composer and fresh-session process readiness', flush=True)
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/factory-chat-startup'))
    parser.add_argument('--browser', choices=('chromium', 'firefox'), nargs='+', default=['chromium', 'firefox'])
    args = parser.parse_args()
    check(args.output, args.browser)
