"""Open the shipped chat through either its composer or its onboarding screen."""
import re
import time

from playwright.sync_api import Error, TimeoutError, expect

from browser_command_palette import accept_selected_command


def new_session(frame):
    """Select a fresh chat and wait for its process, not just its new title."""
    frame.get_by_role('button', name='New or resume session', exact=True).click()
    frame.get_by_role('button', name=re.compile(r'\bNew session Start a clean Pi conversation$')).click()
    expect(frame.locator('button.session-heading .session-title')).to_have_text('New session', timeout=20000)
    expect(frame.locator('button.session-heading .status-dot')).to_have_attribute(
        'aria-label', 'ready', timeout=45000)
    expect(frame.locator('article')).to_have_count(0)
    expect(frame.get_by_label('Message Pi', exact=True).locator('.cm-placeholder')).to_be_visible()


def chat_composer(page, editor, *, timeout=90000):
    deadline = time.monotonic() + timeout / 1000
    last_error = None

    def visible(locate):
        nonlocal last_error
        for frame in page.frames[1:]:
            try:
                control = locate(frame)
                if control.count() and control.is_visible():
                    return control
            except Error as error:
                last_error = str(error)
        return None

    def composer():
        return visible(lambda frame: frame.get_by_label('Message Pi', exact=True))

    def onboarding():
        # The launcher shortens the visible label to “New” in a narrow sidebar.
        return visible(lambda frame: frame.locator('.onboarding-view, .onboarding-actions').get_by_role(
            'button', name='New session', exact=True))

    if composer() is None and onboarding() is None:
        editor.locator('.monaco-workbench').click(position={'x': 600, 'y': 400})
        page.keyboard.press('ControlOrMeta+Shift+p')
        editor.locator('.quick-input-widget input').fill('>FrostPi: Focus Chat')
        # Focus Chat can open onboarding. Its composer does not exist until
        # New session is accepted, so that visible result must also complete it.
        accept_selected_command(page, editor, 'FrostPi: Focus Chat',
                                lambda: composer() is not None or onboarding() is not None,
                                timeout=timeout)
    started = False
    while True:
        field = composer()
        if field is not None:
            field.focus()
            expect(field).to_be_focused()
            return field
        if time.monotonic() >= deadline:
            break
        button = onboarding()
        if button is not None and not started:
            remaining = max(1, (deadline - time.monotonic()) * 1000)
            try:
                # Trial checks never dispatch. A temporarily disabled button
                # can settle while a concurrently restored composer wins.
                button.click(trial=True, timeout=min(250, remaining))
            except TimeoutError as error:
                last_error = str(error)
                continue
            # A concurrent restored session can replace onboarding between
            # discovery and dispatch. Do not repeat an uncertain New session
            # action; accept only the independently observed composer below.
            started = True
            try:
                button.click(timeout=max(1, (deadline - time.monotonic()) * 1000))
            except TimeoutError as error:
                last_error = str(error)
        page.wait_for_timeout(25)
    raise AssertionError('Shipped FrostPi composer did not become visible and focused: ' + str(last_error))
