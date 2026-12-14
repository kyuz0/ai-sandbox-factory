"""Exercise FrostPi session models and native Queue and Steer through the installed webview."""
import json
import time

from playwright.sync_api import expect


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
    send(temporary, 'image saved', 'Send as Queue')
    expect(row('image saved')).to_contain_text('1 image')
    expect(queue.get_by_role('button', name='Restore all')).to_be_disabled()
    composer.fill('Factory controls steered')
    temporary.get_by_role('button', name='Choose streaming delivery').click()
    temporary.get_by_role('option', name='Steer').click()
    temporary.get_by_role('button', name='Send as Steer', exact=True).click()
    expect(row('steered')).to_contain_text('Steer')
    composer.fill('Factory controls last')
    temporary.get_by_role('button', name='Choose streaming delivery').click()
    temporary.get_by_role('option', name='Queue').click()
    temporary.get_by_role('button', name='Send as Queue', exact=True).click()
    expect(rows).to_have_text(['Factory controls steered', 'Factory controls image saved', 'Factory controls last'])
    queue.get_by_title('Collapse queued messages').click()
    expect(rows).to_have_count(0)
    queue.get_by_title('Expand queued messages').click()
    expect(row('image saved')).to_contain_text('1 image')
    expect(queue.get_by_role('button', name='Edit queued message')).to_have_count(0)
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'pending-messages.png'))

    inside('touch', '/tmp/factory-controls-release')
    for label in ('steered', 'image saved', 'last'):
        expect_reply(temporary, label)
        expected.append(['Factory controls ' + label, 'fixture-alt'])
    expect(queue).to_have_count(0)
    assert receipts() == expected, receipts()
    page.screenshot(path=str(output / 'delivered-messages.png'))
    print('PASS FrostPi saved and temporary tabs inherited the source model in a two-folder workspace. Pi received the steer before both follow-ups, each exactly once, with the original image.')
