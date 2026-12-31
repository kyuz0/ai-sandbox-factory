"""Rendered layout checks shared by native manager browser fixtures."""


def settle_disclosures(page):
    """Finish real header transitions before measuring or capturing a disclosure."""
    page.locator('details > summary').evaluate_all('''async elements => {
        await Promise.allSettled(elements.flatMap(element =>
            element.getAnimations({subtree:true}).map(animation => animation.finished)));
    }''')


def assert_action_groups(page, *, selector=None):
    """Actions must fit their semantic surface and remain separate hit targets."""
    groups = page.locator(selector or '.library-package .group-actions, .creation-detail .group-actions, .model-catalogue-actions, .collection-row-actions, .draft-footer, .cleanup-actions, .action-menu, .opening-status')
    # A notice arriving between separate locator calls can move the whole page.
    # Measure each boundary and its targets in the same browser layout frame.
    snapshots = groups.evaluate_all("""groups => {
        const visible = node => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden';
        const box = node => node.getBoundingClientRect().toJSON();
        return groups.filter(group => visible(group) && !group.matches(".collection-row-actions:empty")).map(group => ({
            classes: Array.from(group.classList),
            surface: box(group),
            boundary: box(group.closest('.library-package') || group),
            actions: Array.from(group.querySelectorAll(
                'button, input[type="button"], input[type="submit"], [role="button"], [role="menuitem"]'
            )).filter(visible).map(button => ({
                label: button.innerText || button.getAttribute('aria-label'),
                rect: box(button),
            })),
        }));
    }""")
    for group in snapshots:
        surface, boundary = group['surface'], group['boundary']
        assert surface['width'] > 0 and surface['height'] > 0, 'Visible action surface has no geometry'
        assert boundary['width'] > 0 and boundary['height'] > 0
        rectangles = []
        for action in group['actions']:
            label, rect = action['label'], action['rect']
            assert rect['width'] > 0 and rect['height'] > 0, 'Visible action has no current geometry'
            assert rect['x'] >= boundary['x'] - 1 and rect['x'] + rect['width'] <= boundary['x'] + boundary['width'] + 1, f'Action escapes its group: {label}'
            assert rect['y'] >= boundary['y'] - 1 and rect['y'] + rect['height'] <= boundary['y'] + boundary['height'] + 1, f'Action escapes its group vertically: {label}'
            for other in rectangles:
                overlap_x = min(rect['x'] + rect['width'], other['x'] + other['width']) - max(rect['x'], other['x'])
                overlap_y = min(rect['y'] + rect['height'], other['y'] + other['height']) - max(rect['y'], other['y'])
                assert overlap_x <= 1 or overlap_y <= 1, f'Action hit targets overlap: {label}'
            rectangles.append(rect)
        classes = group['classes']
        if any(name in classes for name in ('draft-footer', 'cleanup-actions')) and len(rectangles) > 1:
            secondary = rectangles[0]
            assert secondary and secondary['width'] > 0 and secondary['x'] - surface['x'] <= 24, 'Secondary footer action is stranded away from the left edge'
            primary = rectangles[-1]
            assert primary and primary['width'] > 0 and surface['x'] + surface['width'] - primary['x'] - primary['width'] <= 24, f'Primary footer action is stranded away from the right edge: surface={surface}, primary={primary}'


def assert_field_spacing(page):
    """Measure visible captions and controls together, without reading input values."""
    fields = page.locator('input:not([type=checkbox],[type=radio],[type=hidden]), select, textarea')
    rows = fields.evaluate_all("""fields => fields.flatMap(field => {
        const label = field.labels?.[0];
        if (!label || !field.getClientRects().length || !label.innerText.trim()) return [];
        const caption = label.contains(field) ? label.querySelector(':scope > span') : label;
        if (!caption) throw Error('Missing separate caption for ' + field.id);
        const a = caption.getBoundingClientRect(), b = field.getBoundingClientRect();
        const css = getComputedStyle(field);
        return [{id: field.id || caption.innerText.slice(0, 50), gap: b.top - a.bottom,
            offset: b.left - a.left, size: Math.min(a.height, a.width, b.height, b.width),
            padding: css.padding}];
    })""")
    for row in rows:
        assert row['size'] > 0 and abs(row['offset']) <= 1, row
        assert abs(row['gap'] - 8) < 0.5, row
        assert row['padding'] == '7px 12px', row
    switches = page.locator('label.toggle-label input').evaluate_all("""inputs => inputs.flatMap(input => {
        if (!input.getClientRects().length) return [];
        const caption = input.nextElementSibling;
        const a = input.getBoundingClientRect(), b = caption.getBoundingClientRect();
        return [{label: caption.innerText, gap: b.left - a.right,
            size: Math.min(a.height, a.width, b.height, b.width),
            offset: (a.top + a.bottom - b.top - b.bottom) / 2}];
    })""")
    for switch in switches:
        assert switch['size'] > 0 and abs(switch['offset']) <= 1, switch
        assert abs(switch['gap'] - 12) < 0.5, switch
    return rows


def assert_review_actions(page, action, output):
    """The review must work even when the desktop clips the bottom of a tall window."""
    original = page.viewport_size
    bar = page.locator('.review-actions')
    try:
        for width, height in ((1876, 771), (1920, 1080), (820, 700), (390, 700), (667, 320)):
            page.set_viewport_size({'width': width, 'height': height})
            for fraction in (0, .5, 1):
                page.evaluate("""fraction => window.scrollTo({top: fraction *
                    (document.documentElement.scrollHeight - innerHeight), behavior: 'instant'})""", fraction)
                assert_action_groups(page, selector='.review-actions')
                buttons = bar.locator('button').evaluate_all("""buttons => buttons.map(button => {
                    const r = button.getBoundingClientRect();
                    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                    return {visible: r.width > 0 && r.height > 0 && r.left >= 0 && r.right <= innerWidth &&
                        r.top >= 0 && r.bottom <= Math.min(innerHeight, 771) && button.contains(hit),
                        label: button.innerText, top: r.top, bottom: r.bottom};
                })""")
                assert len(buttons) == 2 and all(item['visible'] for item in buttons), (action, width, fraction, buttons)
                if fraction == 0 and action == 'stop':
                    page.screenshot(path=str(output / f'stop-{width}.png'))
            assert_page_width(page)
    finally:
        page.set_viewport_size(original)
        page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")


def assert_confirmation_spacing(page, field, output=None):
    previous = page.viewport_size
    try:
        for width in (1440, 820, 390):
            page.set_viewport_size({'width': width, 'height': 900})
            field.focus()
            field.evaluate("el => el.scrollIntoView({block:'center'})")
            rect = field.bounding_box()
            assert rect and rect['width'] > 0 and rect['height'] > 0
            assert field.evaluate("el => el === document.activeElement")
            identity = field.get_attribute('id')
            assert identity and any(row['id'] == identity for row in assert_field_spacing(page))
            if output:
                page.screenshot(path=str(output / f'confirmation-{width}.png'))
    finally:
        page.set_viewport_size(previous)


def assert_network_comparison(page):
    from playwright.sync_api import expect
    summary = page.locator('.network-comparison:visible > summary')
    region = page.get_by_role('region', name='Network modes', exact=True)
    expect(summary).to_have_text('Compare network modes')
    expect(region).to_have_count(0)
    summary.press('Enter')
    expect(region.get_by_role('columnheader')).to_have_text(
        ['Main sandbox', 'Restricted', 'All public websites', 'Unrestricted'])
    page.keyboard.press('Tab')
    expect(region).to_be_focused()
    previous = page.viewport_size
    try:
        for width, height in ((1440, 900), (820, 720), (390, 650), (320, 580)):
            page.set_viewport_size({'width': width, 'height': height})
            settle_disclosures(page)
            assert_page_width(page)
            for fraction in (0, 0.5, 1):
                assert region.evaluate('''(box, part) => {
                    box.scrollLeft = part * (box.scrollWidth - box.clientWidth);
                    box.scrollTop = part * (box.scrollHeight - box.clientHeight);
                    const corner = box.querySelector("th").getBoundingClientRect();
                    const rect = box.getBoundingClientRect();
                    return Math.abs(corner.top - rect.top) <= 2 && Math.abs(corner.left - rect.left) <= 2
                        && corner.right < rect.right && corner.bottom < rect.bottom
                        && rect.left >= 0 && rect.right <= innerWidth + 1;
                }''', fraction), (width, fraction)
    finally:
        page.set_viewport_size(previous)
    summary.press('Space')
    expect(region).to_have_count(0)
    expect(summary).to_be_focused()


def assert_page_width(page):
    assert_field_spacing(page)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'The page spills horizontally; intentional table scrolling must stay inside its wrapper'


def assert_action_error_revealed(page, error):
    """An explicit failed action must reveal its current error without manual scrolling."""
    from playwright.sync_api import expect
    expect(error).to_be_focused()
    assert error.evaluate('''node => {
        const box = node.getBoundingClientRect();
        const footer = document.querySelector('.draft-footer');
        const bottom = footer ? Math.min(innerHeight, footer.getBoundingClientRect().top) : innerHeight;
        const hit = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
        return box.width > 0 && box.height > 0 && box.top >= 0 && box.bottom <= bottom && node.contains(hit);
    }'''), 'The focused action error is clipped, covered or below the visible form'


def expand_creation_sections(page):
    """Use the real disclosure controls before exercising optional creation fields."""
    from playwright.sync_api import expect
    next_step = page.get_by_role('button', name='Continue to settings', exact=True)
    groups = page.locator('details.creation-group')
    # A resumed Expert draft may still be loading over the Simple workspace.
    expect(next_step.or_(groups.filter(visible=True).first).first).to_be_visible()
    if next_step.is_visible():
        next_step.click()
    expect(groups.first).to_be_visible()
    # Agent choices can add sections while the workspace step is closing.
    expect(page.get_by_text('Loading choices for this coding agent and profile…', exact=True)).to_be_hidden()
    for group in groups.all():
        if group.get_attribute('open') is None:
            group.locator(':scope > summary').click()
            expect(group).to_have_js_property('open', True)
    expect(page.locator('details.creation-group:not([open])')).to_have_count(0)


def stub_application_update(page):
    """Unrelated browser fixtures must not contact the release service."""
    page.route('**/api/application-update', lambda route: route.fulfill(json={
        'installed':'0.0.0+fixture', 'available':None, 'command':['pipx','upgrade','ai-sandbox-factory'], 'pipx':False}))


def assert_modal_actions(page, dialog, dismiss, *, output, scroll=None, require_scroll=False):
    """Hit-test the fixed heading and exit at the top, middle and end of each surface."""
    viewport = page.viewport_size
    heading = dialog.get_by_role('heading', level=2).first
    body = dialog.locator(':scope > .modal-body')
    scroll = scroll if scroll is not None else body

    def fixed_rect(element):
        return element.evaluate('''node => {
            const r = node.getBoundingClientRect();
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            if (r.width <= 0 || r.height <= 0 || r.left < 0 || r.top < 0 ||
                r.right > innerWidth + 1 || r.bottom > innerHeight + 1 || !node.contains(hit))
                throw Error("Clipped or covered dialog control: " + node.textContent);
            return [r.x, r.y, r.width, r.height];
        }''')

    assert dialog.evaluate('''node => {
        const outside = document.querySelector('nav[aria-label="Main navigation"] button');
        if (!outside || !node.contains(document.activeElement)) return false;
        outside.focus({preventScroll: true});
        return node.contains(document.activeElement);
    }'''), 'Focus escaped the native modal'

    try:
        for width, height in ((1440, 900), (820, 700), (390, 650)):
            page.set_viewport_size({'width': width, 'height': height})
            assert_page_width(page)
            scroll.evaluate('e => { e.scrollTop = 0; }')
            initial = [fixed_rect(heading), fixed_rect(dismiss)]
            assert dialog.evaluate('e => e.scrollHeight <= e.clientHeight + 1 && e.scrollWidth <= e.clientWidth + 1'), 'Dialog frame scrolls'
            actions = dialog.locator(':scope > .modal-actions, :scope > .cleanup-actions')
            if actions.count() and actions.get_by_role('button').count() > 1:
                assert actions.evaluate('''group => {
                    const bounds = group.getBoundingClientRect(), buttons = group.querySelectorAll('button');
                    return Math.abs(buttons[0].getBoundingClientRect().left - bounds.left) <= 1 &&
                        Math.abs(buttons[buttons.length - 1].getBoundingClientRect().right - bounds.right) <= 1;
                }'''), 'The secondary and primary dialog actions are not aligned to the footer edges'
            assert scroll.evaluate('e => e.scrollWidth <= e.clientWidth + 1'), 'Dialog contents require horizontal scrolling'
            room = scroll.evaluate('e => e.scrollHeight - e.clientHeight')
            if require_scroll:
                assert room > 1, f'Long content did not overflow at {width}px'
            if room > 1:
                scroll.hover()
                for target in (room // 2, room):
                    position = scroll.evaluate('e => e.scrollTop')
                    page.mouse.wheel(0, target - position)
                    scroll.evaluate('''async (node, target) => {
                        const deadline = performance.now() + 5000;
                        while (Math.abs(node.scrollTop - target) > 1) {
                            if (performance.now() > deadline) throw Error("Wheel failed to reach " + target + "; actual " + node.scrollTop);
                            await new Promise(requestAnimationFrame);
                        }
                    }''', target)
                    assert [fixed_rect(heading), fixed_rect(dismiss)] == initial, 'Scrolling moved the dialog heading or dismissal action'
                    assert dialog.evaluate('e => e.scrollTop === 0')
            page.screenshot(path=str(output.with_name(f'{output.name}-{width}.png')))
            scroll.evaluate('e => { e.scrollTop = 0; }')
    finally:
        page.set_viewport_size(viewport)


def check_recovery_notice_dismissal(page, kind, output):
    """Dismiss a real pending submission and an unreadable receipt without consuming either."""
    from playwright.sync_api import expect

    prefix = f'factory-manager-{kind.lower()}-submission-v1:'
    receipt = page.evaluate('''prefix => {
        const keys = Object.keys(sessionStorage).filter(k => k.startsWith(prefix));
        if (keys.length !== 1) throw Error("Expected one receipt for this fixture");
        return [keys[0], sessionStorage.getItem(keys[0])];
    }''', prefix)
    key, original = receipt
    viewport = page.viewport_size

    def dismiss(label, saved):
        close = page.get_by_role('button', name=label, exact=True)
        expect(close).to_be_visible()
        for width in (1440, 820, 390):
            page.set_viewport_size({'width': width, 'height': 850})
            close.scroll_into_view_if_needed()
            assert close.evaluate('''button => {
                const box=button.getBoundingClientRect(), parent=button.parentElement.getBoundingClientRect();
                return box.width>0 && box.height>0 && box.left>=0 && box.right<=innerWidth &&
                    box.left>=parent.left && box.right<=parent.right && box.top>=parent.top && box.bottom<=parent.bottom &&
                    button.contains(document.elementFromPoint(box.x + box.width/2, box.y + box.height/2));
            }'''), f'{label} is clipped or covered at {width}px'
        page.screenshot(path=str(output / f'{label.replace(" ", "-").lower()}-390.png'))
        close.focus()
        close.press('Enter')
        expect(close).to_have_count(0)
        assert page.evaluate('key => sessionStorage.getItem(key)', key) == saved
        assert page.evaluate('document.activeElement.matches(\'nav[aria-label="Main navigation"] button[aria-current="page"], .requests-button\')')

    try:
        dismiss(f'Dismiss {kind} notice', original)
        page.evaluate('key => sessionStorage.setItem(key, "{")', key)
        page.reload()
        dismiss(f'Dismiss {kind} recovery notice', '{')
    finally:
        page.evaluate('([key,value]) => sessionStorage.setItem(key,value)', receipt)
        page.set_viewport_size(viewport)
    page.reload()
    expect(page.get_by_role('button', name=f'Dismiss {kind} notice', exact=True)).to_be_visible()
