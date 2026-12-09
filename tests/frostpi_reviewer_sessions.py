"""Reviewer overrides belong to a live chat and reset with its Pi process."""
import re
import time

from playwright.sync_api import expect

from frostpi_session_controls import new_panel


def check(page, frame, send, inside, output):
    def send_to(target, message):
        target.get_by_label('Message Pi', exact=True).fill(message)
        target.get_by_role('button', name='Send to Pi', exact=True).click()

    def settings(expected, target=frame):
        send_to(target, '/auto-review-settings')
        card = target.locator('section.extension-ui-card').filter(
            has=target.get_by_role('button', name='Reviewer model', exact=True)).last
        expect(card).to_be_visible()
        expect(card.locator('.extension-ui-title')).to_contain_text(expected)
        return card

    send('Factory chat reviewer first')
    expect(frame.get_by_text('CHAT REPLY reviewer first', exact=True)).to_be_visible(timeout=30000)
    card = settings('Current chat model (fixture/fixture)')
    card.get_by_role('button', name='Reviewer model', exact=True).click()
    frame.get_by_role('button', name='fixture/fixture-alt', exact=True).click()
    expect(frame.get_by_text(re.compile(r'Reviewer updated for this chat\. fixture/fixture-alt'))).to_be_visible(timeout=15000)

    frame.get_by_role('button', name='New or resume session', exact=True).click()
    peer = new_panel(page, frame.get_by_text('New session in editor tab', exact=True))
    expect(peer.locator('button.session-heading .status-dot')).to_have_attribute('aria-label', 'ready', timeout=45000)
    send_to(peer, 'Factory chat reviewer second')
    expect(peer.get_by_text('CHAT REPLY reviewer second', exact=True)).to_be_visible(timeout=30000)
    card = settings('Current chat model (fixture/fixture)', peer)
    card.get_by_role('button', name='Cancel', exact=True).click()
    expect(frame.get_by_text('CHAT REPLY reviewer first', exact=True)).to_be_visible()
    card = settings('fixture/fixture-alt')
    card.get_by_role('button', name='Cancel', exact=True).click()

    def processes():
        return {line.split()[0] for line in inside('ps', '-eo', 'pid,comm,args').splitlines()
                if len(line.split()) > 2 and (line.split()[1] == 'pi' or '--mode rpc' in line)}

    before = processes()
    assert len(before) >= 2, 'Both live chats must have their own Pi runtime'
    frame.get_by_role('button', name='Session actions', exact=True).click()
    frame.locator('.session-menu button').filter(has_text='Restart Pi process').click()
    deadline = time.monotonic() + 45
    while True:
        current = processes()
        if len(current - before) == 1 and len(before - current) == 1:
            break
        assert time.monotonic() < deadline, f'Only the selected Pi process must restart: {before}, {current}'
        page.wait_for_timeout(100)
    expect(frame.locator('button.session-heading .status-dot')).to_have_attribute('aria-label', 'ready', timeout=45000)
    card = settings('Current chat model (fixture/fixture)')
    card.get_by_role('button', name='Cancel', exact=True).click()
    expect(frame.get_by_text('CHAT REPLY reviewer first', exact=True)).to_be_visible()
    page.screenshot(path=str(output / 'reviewer-session-isolation.png'))
    print('PASS FrostPi: reviewer override stays in its live chat, the peer keeps its default, and restart restores the default with history intact.', flush=True)
