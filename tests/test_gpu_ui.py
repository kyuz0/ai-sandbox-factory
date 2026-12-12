"""GPU selection remains compact, keyboard accessible and draft preserving."""
import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Button, Collapsible, Input

from ai_sandbox_factory.gpu_ui import GPUChoices
from ai_sandbox_factory.operations import DEFAULT_SETTINGS, update_changes
from ai_sandbox_factory.sandbox_tui import Cockpit, SettingsForm, preset
from ai_sandbox_factory.tui_widgets import Checkbox
from test_tui import FakeService
from tui_geometry import settle_scroll


class GPUForms(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.runner = asyncio.Runner()
    @classmethod
    def tearDownClass(cls): cls.runner.close()
    def _callTestMethod(self, method): self.runner.run(method())

    async def test_resources_selection_paging_filter_collapse_and_collect(self):
        rows = [{'id': f'intel:0000:{i:02x}:02.0:9a60',
                 'label': f'Intel GPU {i:02d} · Synthetic renderer with a descriptive label',
                 'device': f'/dev/dri/renderD{128+i}'} for i in range(12)]
        for size in ((80, 24), (120, 40)):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                service = FakeService([])
                service.gpus = lambda: (copy.deepcopy(rows), [])
                with patch('ai_sandbox_factory.sandbox_tui.load_defaults', return_value=copy.deepcopy(DEFAULT_SETTINGS)), \
                        patch('ai_sandbox_factory.updates.available_update', return_value=None):
                    app = Cockpit(root, service)
                    async with app.run_test(size=size) as pilot:
                        await app.workers.wait_for_complete()
                        draft = preset('base', copy.deepcopy(DEFAULT_SETTINGS))
                        draft.update(name='gpu-ui-fixture', workspace=str(root), local_model_ports=None,
                                     model_providers={}, gpus=[])
                        form = SettingsForm(draft, editing=True, setting='resources')
                        await app.push_screen(form)
                        await pilot.pause()
                        choices = form.query_one(GPUChoices)
                        disclosure = choices.query_one('#gpu-access', Collapsible)
                        self.assertTrue(disclosure.collapsed)
                        self.assertEqual(disclosure.title, 'GPU access · Off')
                        disclosure.collapsed = False
                        first = choices.query_one('#gpu-choice-0', Checkbox)
                        first.scroll_visible(animate=False)
                        await settle_scroll(pilot, first, form.query_one('.form'))
                        self.assertTrue(form.query_one('.form').region.contains_region(first.region))
                        self.assertTrue(await pilot.click('#gpu-choice-0'))
                        await pilot.pause()
                        self.assertEqual(choices.selected(), [rows[0]['id']])
                        search = choices.query_one('#gpu-search', Input)
                        search.value = rows[11]['id']
                        await pilot.pause()
                        last = choices.query_one('#gpu-choice-11', Checkbox)
                        self.assertTrue(last.display)
                        self.assertFalse(first.display)
                        last.scroll_visible(animate=False)
                        await settle_scroll(pilot, last, form.query_one('.form'))
                        self.assertTrue(form.query_one('.form').region.contains_region(last.region))
                        self.assertTrue(await pilot.click('#gpu-choice-11'))
                        await pilot.pause()
                        self.assertEqual(choices.selected(), sorted([rows[0]['id'], rows[11]['id']]))
                        disclosure.collapsed = True
                        await pilot.pause()
                        self.assertEqual(disclosure.title, 'GPU access · 2 selected')
                        disclosure.collapsed = False
                        search.value = ''
                        await pilot.pause()
                        self.assertTrue(first.value)
                        self.assertTrue(last.value)
                        collected, _ = form.collect()
                        self.assertEqual(update_changes(collected)['gpus'], choices.selected())
                        clear = choices.query_one('#gpu-clear', Button)
                        clear.scroll_visible(animate=False)
                        await settle_scroll(pilot, clear, form.query_one('.form'))
                        self.assertTrue(form.query_one('.form').region.contains_region(clear.region))
                        self.assertTrue(await pilot.click('#gpu-clear'))
                        await pilot.pause()
                        self.assertEqual(choices.selected(), [])
                        self.assertEqual(disclosure.title, 'GPU access · Off')
                        await app.pop_screen()


if __name__ == '__main__':
    unittest.main()
