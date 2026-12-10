"""Rendered layout checks shared by native manager browser fixtures."""


def settle_disclosures(page):
    """Finish real header transitions before measuring or capturing a disclosure."""
    page.locator('details > summary').evaluate_all('''async elements => {
        await Promise.allSettled(elements.flatMap(element =>
            element.getAnimations({subtree:true}).map(animation => animation.finished)));
    }''')


def assert_action_groups(page):
    """Actions must fit their semantic surface and remain separate hit targets."""
    groups = page.locator('.library-package .group-actions, .creation-detail .group-actions, .collection-row-actions, .draft-footer, .cleanup-actions, .action-menu, .opening-status')
    for group in groups.all():
        if not group.is_visible():
            continue
        surface = group.bounding_box()
        assert surface and surface['width'] > 0 and surface['height'] > 0, 'Visible action surface has no geometry'
        card = group.locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," library-package ")][1]')
        boundary = card.bounding_box() if card.count() else surface
        assert boundary and boundary['width'] > 0 and boundary['height'] > 0
        rectangles = []
        for button in group.get_by_role('button').all() + group.get_by_role('menuitem').all():
            if not button.is_visible():
                continue
            rect = button.bounding_box()
            assert rect and rect['width'] > 0 and rect['height'] > 0, 'Visible action has no current geometry'
            label = button.inner_text() or button.get_attribute('aria-label')
            assert rect['x'] >= boundary['x'] - 1 and rect['x'] + rect['width'] <= boundary['x'] + boundary['width'] + 1, f'Action escapes its group: {label}'
            assert rect['y'] >= boundary['y'] - 1 and rect['y'] + rect['height'] <= boundary['y'] + boundary['height'] + 1, f'Action escapes its group vertically: {label}'
            for other in rectangles:
                overlap_x = min(rect['x'] + rect['width'], other['x'] + other['width']) - max(rect['x'], other['x'])
                overlap_y = min(rect['y'] + rect['height'], other['y'] + other['height']) - max(rect['y'], other['y'])
                assert overlap_x <= 1 or overlap_y <= 1, f'Action hit targets overlap: {label}'
            rectangles.append(rect)
        classes = (group.get_attribute('class') or '').split()
        if any(name in classes for name in ('draft-footer', 'cleanup-actions')) and len(rectangles) > 1:
            secondary = group.get_by_role('button').first.bounding_box()
            assert secondary and secondary['width'] > 0 and secondary['x'] - surface['x'] <= 24, 'Secondary footer action is stranded away from the left edge'
            primary = group.get_by_role('button').last.bounding_box()
            assert primary and primary['width'] > 0 and surface['x'] + surface['width'] - primary['x'] - primary['width'] <= 24, f'Primary footer action is stranded away from the right edge: surface={surface}, primary={primary}'


def assert_page_width(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'The page spills horizontally; intentional table scrolling must stay inside its wrapper'


def expand_creation_sections(page):
    """Use the real disclosure controls before exercising optional creation fields."""
    from playwright.sync_api import expect
    groups = page.locator('details.creation-group')
    expect(groups.first).to_be_visible()
    for group in groups.all():
        if group.get_attribute('open') is None:
            group.locator(':scope > summary').click()


def stub_application_update(page):
    """Unrelated browser fixtures must not contact the release service."""
    page.route('**/api/application-update', lambda route: route.fulfill(json={
        'installed':'0.0.0+fixture', 'available':None, 'command':['pipx','upgrade','ai-sandbox-factory'], 'pipx':False}))
