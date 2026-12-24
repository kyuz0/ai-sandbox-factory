"""One installed category declaration supplies terminal and browser navigation."""
import json
from pathlib import Path
import unittest

from ai_sandbox_factory import editor_settings, primary_workspace, settings_catalog


class SharedCategories(unittest.TestCase):
    def test_catalog_has_unique_known_orders_and_actual_category_fields(self):
        path = Path(settings_catalog.__file__).parent / 'browser_assets/settings-categories.json'
        value = json.loads(path.read_text())
        self.assertEqual(set(value), {'categories', 'pi', 'hermes', 'opencode', 'native', 'native_overrides'})
        self.assertEqual(set(value['categories']), set(value['pi']) | set(value['native']))
        for order in ('pi', 'hermes', 'opencode', 'native'):
            self.assertEqual(len(value[order]), len(set(value[order])))
        for key, row in value['categories'].items():
            with self.subTest(category=key):
                self.assertEqual(set(row), set(settings_catalog.Category._fields))
                self.assertTrue(isinstance(row['label'], str) and row['label'])
                self.assertTrue(isinstance(row['section'], str) and row['section'])
                self.assertTrue(row['focus'] is None or isinstance(row['focus'], str))
                self.assertEqual(settings_catalog.Category(**row)._asdict(), row)
        self.assertEqual(list(settings_catalog.CATEGORIES), value['pi'])
        self.assertLessEqual(set(value['native_overrides']), set(value['native']))
        for key, row in value['native_overrides'].items():
            self.assertLessEqual(set(row), set(settings_catalog.Category._fields))
            self.assertEqual(settings_catalog.PRIMARY_CATEGORIES[key]._asdict(), value['categories'][key] | row)
        for key, row in settings_catalog.CATEGORIES.items():
            self.assertEqual(row._asdict(), value['categories'][key])

    def test_native_categories_retain_agent_specific_focus_and_editor_filter(self):
        for agent in primary_workspace.AGENTS:
            actual = settings_catalog.categories(agent)
            if agent == 'pi':
                self.assertIs(actual, settings_catalog.CATEGORIES)
                continue
            if agent in ('hermes', 'opencode'):
                self.assertEqual(list(actual), ['models', 'editor-settings', 'folders', 'network-settings',
                                                *(['primary-browser'] if agent == 'opencode' else []),
                                                'system-prompt', 'connectors', 'resources'])
                continue
            expected = [key for key in settings_catalog.PRIMARY_CATEGORIES
                        if key != 'editor-settings' or len(editor_settings.modes(agent)) > 1]
            self.assertEqual(list(actual), expected)
            self.assertEqual(actual['network-settings'].label, settings_catalog.CATEGORIES['network-settings'].label)
            self.assertEqual(actual['network-settings'].focus, agent + '-web-search')


if __name__ == '__main__':
    unittest.main()
