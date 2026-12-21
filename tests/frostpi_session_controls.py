"""Exercise FrostPi session models and editable Queue and Steer through the installed webview."""
import json
import time

from playwright.sync_api import expect

from manager_geometry import assert_action_groups, assert_page_width


PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='


def create_multi_root_workspace(workspace):
    folders = [{'name': 'Primary controls', 'path': 'primary'}, {'name': 'Secondary controls', 'path': 'secondary'}]
    for folder in folders:
        (workspace / folder['path']).mkdir()
    workspace_file = workspace / 'controls.code-workspace'
    workspace_file.write_text(json.dumps({'folders': folders}))
    return workspace_file


def new_panel(page, button):
    existing = set(page.frames)
    button.click()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for frame in page.frames:
            if frame not in existing and frame.locator('.panel-session-header').count():
                return frame
        page.wait_for_timeout(100)
    raise AssertionError(f'No new FrostPi session tab opened. VS Code tabs: {page.get_by_role("tab").all_text_contents()}')


def send(frame, label, action='Send to Pi'):
    frame.get_by_label('Message Pi', exact=True).fill('Factory controls ' + label)
    frame.get_by_role('button', name=action, exact=True).click()


def expect_reply(frame, label):
    expect(frame.get_by_text('CONTROLS REPLY ' + label, exact=True)).to_be_visible(timeout=30000)


def check_session_controls(page, frame, inside, output):
    def receipts():
        return json.loads(inside('cat', '/tmp/factory-controls-requests.json'))

    explorer = page.locator('.explorer-viewlet')
    for name in ('Primary controls', 'Secondary controls'):
        expect(explorer.get_by_text(name, exact=True)).to_be_visible()
    sidebar_model = frame.locator('.model-picker-trigger')
    expect(sidebar_model).to_have_attribute('title', 'fixture/fixture')
    send(frame, 'sidebar')
    expect_reply(frame, 'sidebar')
    expect(frame.get_by_role('button', name='Send to Pi', exact=True)).to_be_visible()

    frame.get_by_role('button', name='New or resume session', exact=True).click()
    source = new_panel(page, frame.get_by_text('New session in editor tab', exact=True))
    source_model = source.locator('.model-picker-trigger')
    expect(source_model).to_have_attribute('title', 'fixture/fixture')
    source_model.click()
    source.get_by_role('button', name='Factory alternate, fixture/fixture-alt', exact=True).click()
    expect(source_model).to_have_attribute('title', 'fixture/fixture-alt')
    send(source, 'source')
    expect_reply(source, 'source')
    expect(sidebar_model).to_have_attribute('title', 'fixture/fixture')

    saved = new_panel(page, source.get_by_role('button', name='New session in editor tab', exact=True))
    expect(saved.locator('.model-picker-trigger')).to_have_attribute('title', 'fixture/fixture-alt')
    expect(saved.locator('.panel-session-header .ephemeral-badge')).to_have_count(0)
    send(saved, 'saved')
    expect_reply(saved, 'saved')
    temporary = new_panel(page, saved.get_by_role('button', name='New temporary session in editor tab', exact=True))
    expect(temporary.locator('.model-picker-trigger')).to_have_attribute('title', 'fixture/fixture-alt')
    expect(temporary.locator('.panel-session-header .ephemeral-badge')).to_have_text('Temporary')
    send(temporary, 'temporary')
    expect_reply(temporary, 'temporary')
    expect(sidebar_model).to_have_attribute('title', 'fixture/fixture')
    expected = [['Factory controls sidebar', 'fixture']]
    expected.extend(['Factory controls ' + label, 'fixture-alt'] for label in ('source', 'saved', 'temporary'))
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'inherited-model.png'))

    send(temporary, 'hold')
    expect(temporary.get_by_role('button', name='Stop response', exact=True)).to_be_visible()
    expected.append(['Factory controls hold', 'fixture-alt'])
    deadline = time.monotonic() + 30
    while receipts() != expected and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert receipts() == expected, receipts()

    queue = temporary.get_by_role('region', name='Queued prompts')
    rows = queue.locator('.queued-text')

    def row(label):
        return queue.get_by_role('listitem').filter(has=temporary.get_by_text('Factory controls ' + label, exact=True))

    composer = temporary.get_by_label('Message Pi', exact=True)
    composer.evaluate('''(editor, png) => {
        const bytes = Uint8Array.from(atob(png), ch => ch.charCodeAt(0));
        const data = new DataTransfer();
        data.items.add(new File([bytes], 'queued.png', {type: 'image/png'}));
        editor.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
    }''', PNG)
    expect(temporary.locator('.attachment-item')).to_have_count(1)
    send(temporary, 'image draft', 'Send as Queue')
    expect(row('image draft')).to_contain_text('1 image')
    restore = queue.get_by_role('button', name='Restore all')
    expect(restore).to_be_enabled()
    send(temporary, 'last', 'Send as Queue')
    send(temporary, 'next', 'Send as Queue')
    discard = 'discard ' + 'very-long-message-' * 30
    send(temporary, discard, 'Send as Queue')
    composer.fill('Factory controls unsent')
    picker = temporary.get_by_role('button', name='Choose streaming delivery')
    picker.press('Enter')
    option = temporary.get_by_role('option', name='Queue')
    expect(option).to_be_focused()
    option.press('ArrowUp')
    temporary.get_by_role('option', name='Steer').press('Enter')
    expect(temporary.get_by_role('button', name='Send as Steer')).to_be_visible()
    picker.click()
    temporary.get_by_role('option', name='Queue').click()
    original = page.viewport_size
    for width in (1440, 1000, 760):
        page.set_viewport_size({'width': width, 'height': 900})
        expect(row(discard)).to_be_visible()
        row(discard).scroll_into_view_if_needed()
        temporary.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))')
        assert_page_width(temporary)
        assert_action_groups(temporary, selector='.pending-row, .streaming-send-group')
        assert queue.evaluate('(node) => node.getBoundingClientRect().bottom <= document.querySelector(".streaming-send-group").getBoundingClientRect().top')
        picker.click()
        option = temporary.get_by_role('option', name='Queue')
        expect(option).to_be_focused()
        option.press('Escape')
        expect(picker).to_be_focused()
        expect(temporary.get_by_role('listbox', name='Streaming delivery')).to_have_count(0)
        page.screenshot(path=str(output / f'queue-{width}.png'))
    page.set_viewport_size(original)
    composer.fill('')
    row(discard).get_by_role('button', name='Remove queued message').click()
    row('next').get_by_role('button', name='Move up').click()
    expect(rows).to_have_text(['Factory controls image draft', 'Factory controls next', 'Factory controls last'])
    row('image draft').get_by_role('button', name='Edit queued message').press('Enter')
    field = queue.get_by_role('textbox', name='Edit queued message')
    expect(field).to_be_focused()
    field.fill('Factory controls image saved')
    queue.get_by_role('button', name='Save', exact=True).click()
    expect(row('image saved')).to_contain_text('1 image')
    page.screenshot(path=str(output / 'editable-follow-ups.png'))
    row('image saved').get_by_role('button', name='Steer', exact=True).press('Enter')
    expect(row('image saved').locator('.queued-badge')).to_have_text('Steer')
    expect(row('image saved').get_by_role('button', name='Steer', exact=True)).to_have_count(0)
    # Pi now owns the image. Its native clear_queue returns only text.
    expect(restore).to_be_disabled()
    expect(rows).to_have_text(['Factory controls image saved', 'Factory controls next', 'Factory controls last'])
    queue.get_by_title('Collapse queued messages').click()
    expect(rows).to_have_count(0)
    queue.get_by_title('Expand queued messages').click()
    expect(row('image saved')).to_contain_text('1 image')
    expect(queue.get_by_role('button', name='Edit queued message')).to_have_count(2)
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'pending-messages.png'))

    inside('touch', '/tmp/factory-controls-release')
    for label in ('image saved', 'next', 'last'):
        expect_reply(temporary, label)
        expected.append(['Factory controls ' + label, 'fixture-alt'])
    expect(queue).to_have_count(0)
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'delivered-messages.png'))
    inside('rm', '/tmp/factory-controls-release')
    send(temporary, 'hold')
    expected.append(['Factory controls hold', 'fixture-alt'])
    deadline = time.monotonic() + 30
    while receipts() != expected and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert receipts() == expected, receipts()
    send(temporary, 'resume', 'Send as Queue')
    expect(row('resume')).to_be_visible()
    temporary.get_by_role('button', name='Stop response', exact=True).click()
    resume = row('resume').get_by_role('button', name='Send now', exact=True)
    expect(resume).to_be_enabled()
    expect(row('resume')).to_contain_text('Interrupted')
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'interrupted-follow-up.png'))
    resume.click()
    expect_reply(temporary, 'resume')
    expect(queue).to_have_count(0)
    assert receipts() == expected + [['Factory controls resume', 'fixture-alt']], receipts()
    print('PASS FrostPi saved and temporary tabs inherited the source model in a two-folder workspace. Pi received the steer before both follow-ups, each exactly once, with the original image.')
