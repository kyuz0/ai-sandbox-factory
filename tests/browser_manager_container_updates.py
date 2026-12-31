"""Review long, paged Factory update lists through an installed manager."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from playwright.sync_api import expect, sync_playwright
from manager_geometry import assert_action_groups, assert_page_width, assert_review_actions, assert_modal_actions


def check(cli, output):
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as working, sync_playwright() as pw:
        root = Path(working)
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), SANDBOX_REGISTRY_DIR=str(root / 'library'))
        env.pop('PYTHONPATH', None)

        def run(*args):
            return subprocess.check_output([cli, '--state-dir', str(root / 'state'), *args],
                                           cwd=root, env=env, text=True).strip()

        def inventory(route):
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), 'factory_updates': counts})

        items = [dict(name=f'custom-profile-test-{i:02}', status='available', profile='Custom', state='running',
                      changes=[dict(label='Network gateways', count=4, members=['gateway-' + 'abc'*30]*4)],
                      notes=[], effects=['Network requests may be interrupted.']) for i in range(31)]
        names = [item['name'] for item in items]
        items.append(dict(name='unavailable',status='unknown',attention=True,profile='Base',state='unknown',changes=[],
                          effects=[],notes=['Check the engine and review again.']))
        review = dict(revision='a'*32, selected=names, items=items)
        try:
            for engine in ('chromium','firefox'):
                browser = getattr(pw, engine).launch()
                page = browser.new_page()
                page.set_default_timeout(30000)
                counts = dict(total=2, available=0, unknown=0)
                errors, sent = [], []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.route('**/api/inventory*',inventory)
                page.route('**/api/container-updates/review',lambda r:r.fulfill(json=review))

                def submit(route):
                    sent.append(route.request.post_data_json)
                    route.abort()

                page.route('**/api/container-updates/apply',submit)
                page.goto(run('web','--no-browser'))

                def button(label):
                    return page.get_by_role('button',name=label,exact=True)

                panel = page.get_by_role('region', name='Factory-managed containers')
                refresh = button('Refresh')
                expect(refresh).to_be_enabled()
                expect(panel).to_have_count(0)
                expect(button('Review across all sandboxes')).to_have_count(0)
                counts.update(unknown=1)
                refresh.click()
                expect(panel).to_contain_text('Couldn’t check container updates for 1 sandbox')
                expect(panel).not_to_contain_text('0 of')
                expect(button('Review across all sandboxes')).to_be_enabled()
                counts.update(available=1)
                refresh.click()
                expect(panel).to_contain_text('Factory container updates for 1 sandbox')
                expect(panel).to_contain_text('Couldn’t check')
                for width in (1440, 820, 390):
                    page.set_viewport_size(dict(width=width, height=720))
                    assert_page_width(page)
                    expect(button('Review across all sandboxes')).to_be_in_viewport()
                button('Review across all sandboxes').focus()
                counts.update(available=0, unknown=0)
                expect(panel).to_have_count(0, timeout=15000)  # Automatic inventory refresh
                expect(button('Review across all sandboxes')).to_have_count(0)
                expect(page.get_by_role('textbox', name='Find a sandbox')).to_be_focused()
                counts.update(available=2)
                refresh.click()
                expect(panel).to_contain_text('Factory container updates for 2 sandboxes')
                expect(panel).not_to_contain_text('Couldn’t check')
                small = [dict(item, state='stopped', effects=[], attention=False) for item in items[:2]]
                small[0].update(workspace_update=True, profile='Built-in',
                                notes=['Workspace update available separately under Maintenance.'])
                review.update(selected=names[:2], items=small)
                button('Review across all sandboxes').press('Enter')
                expect(button('Update Factory containers in 2 sandboxes')).to_be_enabled()
                expect(page.get_by_role('searchbox')).to_have_count(0)
                expect(page.get_by_label('Selected only')).to_have_count(0)
                expect(page.get_by_role('row').filter(has_text=names[0])).to_have_count(1)
                expect(button('Troubleshooting')).to_have_count(0)
                expect(page.get_by_text('Network requests may be interrupted.')).to_have_count(0)
                for width in (1440,820,390):
                    page.set_viewport_size(dict(width=width,height=720))
                    assert_page_width(page)
                    assert_action_groups(page)
                    page.screenshot(path=str(output / f'{engine}-stopped-{width}.png'))
                    first = button(names[0]+', view details')
                    first.press('Enter')
                    expect(button('Review workspace update')).to_be_visible()
                    page.keyboard.press('Escape')
                    expect(first).to_be_focused()
                button('Back').click()
                review.update(selected=names, items=items)
                button('Review across all sandboxes').press('Enter')
                expect(page.get_by_text('Network requests may be interrupted.')).to_have_count(1)
                button('Clear all').wait_for()
                assert_review_actions(page,'container updates',output)
                for width in (1440,820,390):
                    page.set_viewport_size(dict(width=width,height=720))
                    assert_page_width(page)
                    assert_action_groups(page)
                    page.screenshot(path=str(output / f'{engine}-{width}.png'))
                    first=button(names[0]+', view details')
                    first.press('Enter')
                    dialog=page.get_by_role('dialog')
                    expect(dialog).to_be_visible()
                    assert_modal_actions(page,dialog,button('Close details'),output=output)
                    page.keyboard.press('Escape')
                    expect(first).to_be_focused()
                button('Clear all').click()
                expect(page.get_by_text('Network requests may be interrupted.')).to_have_count(0)
                expect(button('Update Factory containers in 0 sandboxes')).to_be_disabled()
                button('Select all').click()
                button('Next page').click()
                page.get_by_label('Include '+names[-1]).uncheck()
                search=page.get_by_role('searchbox',name='Search eligible sandboxes')
                search.fill(names[0])
                expect(page.get_by_text('Network requests may be interrupted.')).to_be_visible()
                expect(page.get_by_label('Include '+names[0])).to_be_checked()
                button('Update Factory containers in 30 sandboxes').click()
                expect(page.get_by_role('alert')).to_be_visible()
                expect(page.get_by_role('alert')).to_be_focused()
                button('Retry same submission').click()
                expect(page.get_by_role('alert')).to_be_visible()
                expect(page.get_by_role('alert')).to_be_focused()
                assert len(sent)==2 and sent[0]==sent[1] and sent[0]['selected']==names[:-1], sent
                button('Back').click()
                expect(button('Review across all sandboxes')).to_be_visible()
                button('Review across all sandboxes').click()
                expect(button('Retry same submission')).to_be_visible()
                assert len(sent) == 2  # reopening must never repeat an uncertain submission
                button('Back').click()
                page.evaluate('''() => {
                    const key = Object.keys(sessionStorage).find(k => k.startsWith('factory-container-submission:'));
                    sessionStorage.setItem(key, '{');
                }''')
                button('Review across all sandboxes').click()
                expect(page.get_by_role('alert')).to_contain_text('Check Jobs')
                button('Check again').click()
                expect(button('Clear all')).to_be_visible()
                assert len(sent) == 2
                delayed = []
                page.route('**/api/container-updates/apply', lambda route: delayed.append(route))
                with page.expect_request('**/api/container-updates/apply'):
                    button('Update Factory containers in 31 sandboxes').click()
                button('Back').click()
                expect(button('Review across all sandboxes')).to_be_visible()
                request = delayed[0].request.post_data_json
                job = dict(id=request['review'], invocation=request['invocation'], kind='container-batch', status='running')
                with page.expect_response('**/api/container-updates/apply'):
                    delayed[0].fulfill(json=job)
                page.wait_for_function('''() => !Object.keys(sessionStorage).some(
                    k => k.startsWith('factory-container-submission:'))''')
                expect(button('Review across all sandboxes')).to_be_visible()
                page.route('**/api/jobs', lambda route: route.fulfill(json={'jobs': [job]}))
                button('Review across all sandboxes').click()
                expect(button('View jobs')).to_be_visible()
                expect(button('Update Factory containers in 0 sandboxes')).to_have_count(0)
                assert len(delayed) == 1
                assert not errors, errors
                page.unroute_all(behavior='wait')
                browser.close()
                print(engine,'passed selection, paging, details, geometry and lost-reply retry',flush=True)
        finally:
            run('web','stop')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cli',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    check(args.cli.resolve(),args.output)
