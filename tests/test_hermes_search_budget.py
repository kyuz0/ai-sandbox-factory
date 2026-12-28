"""Factory search budget at the Hermes request and native admission boundaries."""
from copy import deepcopy
from pathlib import Path
import runpy
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ai_sandbox_factory import browser_editor


class SearchBudget(unittest.TestCase):
    def setUp(self):
        module = Path(browser_editor.__file__).parent / 'containers/hermes/factory/search_budget.py'
        install = runpy.run_path(str(module))['install']

        class Controller:
            def _check_loop_cap(self, name, args, signature):
                if name == 'web_search':
                    self._turn_web_search_count += 1
                return 'native'

            def _steer(self, code, name, used, signature, *, message):
                return code, used, message

        self.config = SimpleNamespace(
            DEFAULT_CONFIG={'tool_loop_guardrails': {'loop_caps': {'max_web_searches': 50, 'max_subagents': 5}}},
            _CONFIG_LOCK=RLock(), _LOAD_CONFIG_CACHE={'home': 'old'})
        request = SimpleNamespace(build_planned_kwargs=lambda agent, rows, tools: (rows, tools))
        with patch.dict('sys.modules', {
            'agent': SimpleNamespace(turn_api_request=request),
            'agent.tool_guardrails': SimpleNamespace(ToolCallGuardrailController=Controller),
            'hermes_cli': SimpleNamespace(config=self.config),
        }):
            install()
            install()
        self.plan = request.build_planned_kwargs
        self.guard = Controller()
        self.limit = SimpleNamespace(max_web_searches=3)
        self.guard.config = SimpleNamespace(loop_caps=self.limit)
        self.guard._turn_web_search_count = 0
        self.agent = SimpleNamespace(_tool_guardrails=self.guard)
        self.tools = [{'function': {'name': name, 'description': 'Native'}} for name in ('web_search', 'read_file')]
        self.rows = [{'role': 'system', 'content': 'Original'},
                     {'role': 'user', 'content': [{'type': 'text', 'text': 'Find routes'}]},
                     {'role': 'tool', 'content': 'Source A', 'tool_call_id': 'a'}]

    def test_install_preserves_native_defaults_and_cached_settings(self):
        self.assertEqual(self.config.DEFAULT_CONFIG['tool_loop_guardrails']['loop_caps'],
                         {'max_web_searches': 50, 'max_subagents': 5})
        self.assertEqual(self.config._LOAD_CONFIG_CACHE, {'home': 'old'})

    def test_six_and_ten_are_independent_across_turns(self):
        agents = {}
        for limit in (6, 10):
            guard = type(self.guard)()
            guard.config = SimpleNamespace(loop_caps=SimpleNamespace(max_web_searches=limit))
            agents[limit] = SimpleNamespace(_tool_guardrails=guard)
        for _ in range(2):
            for agent in agents.values():
                agent._tool_guardrails._turn_web_search_count = 0
            for index in range(12):
                for limit, agent in agents.items():
                    guard = agent._tool_guardrails
                    rows, tools = self.plan(agent, self.rows, self.tools)
                    outcome = guard._check_loop_cap('web_search', {}, None)
                    if index < limit:
                        self.assertIn(f'up to {limit} web_search', tools[0]['function']['description'])
                        self.assertEqual(outcome, 'native')
                    else:
                        self.assertFalse(tools)
                        self.assertEqual(guard._turn_web_search_count, limit)
                        self.assertIn('did not run', outcome[-1])
                        for text in ('Source A', 'Answer now', 'new user message', f'{limit} of {limit}'):
                            self.assertIn(text, rows[-1]['content'])

    def test_exact_limit_overflow_and_reset_leave_history_and_tools_intact(self):
        original = deepcopy((self.rows, self.tools))
        for _ in range(3):
            rows, tools = self.plan(self.agent, self.rows, self.tools)
            self.assertEqual(rows, self.rows)
            self.assertIn('up to 3 web_search', tools[0]['function']['description'])
            self.assertEqual(tools[1], self.tools[1])
            self.assertEqual(self.guard._check_loop_cap('web_search', {}, None), 'native')
        for _ in range(2):
            rows, tools = self.plan(self.agent, self.rows, self.tools)
            self.assertEqual(tools, [])
            self.assertEqual(rows[:-1], self.rows[:-1])
            self.assertEqual(rows[-1]['tool_call_id'], 'a')
            for expected in ('Source A', '3 of 3', 'source links', 'another search round', 'new user message'):
                self.assertIn(expected, rows[-1]['content'])
            refusal = self.guard._check_loop_cap('web_search', {}, None)
            self.assertEqual(refusal[:2], ('loop_web_search_cap', 3))
            self.assertEqual(self.guard._check_loop_cap('delegate_task', {}, None), 'native')
        self.assertEqual((self.rows, self.tools), original)
        self.guard._turn_web_search_count = 0
        self.assertTrue(self.plan(self.agent, self.rows, self.tools)[1])
        self.assertEqual(self.guard._check_loop_cap('web_search', {}, None), 'native')

    def test_current_count_only_on_latest_search_batch(self):
        self.guard._turn_web_search_count = 2
        call = {'role': 'assistant', 'tool_calls': [{'function': {'name': 'web_search'}}]}
        history = [*self.rows[:-1], call, self.rows[-1]]
        rows, tools = self.plan(self.agent, history, self.tools)
        self.assertIn('2 of 3 web searches used this turn, 1 left', rows[-1]['content'])
        self.assertTrue(tools)
        self.assertEqual(history[-1]['content'], 'Source A')
        call['tool_calls'][0]['function']['name'] = 'read_file'
        self.assertEqual(self.plan(self.agent, history, self.tools)[0], history)

    def test_disabled_cap_and_multimodal_tool_results(self):
        self.guard._turn_web_search_count = 10
        self.limit.max_web_searches = 0
        self.assertEqual(self.plan(self.agent, self.rows, self.tools), (self.rows, self.tools))
        self.assertEqual(self.guard._check_loop_cap('web_search', {}, None), 'native')
        self.limit.max_web_searches = 11
        self.rows[-1]['content'] = [{'type': 'text', 'text': 'test'}]
        rows, tools = self.plan(self.agent, self.rows, self.tools)
        self.assertEqual(rows[-1]['content'][:-1], self.rows[-1]['content'])
        self.assertIn('11 of 11', rows[-1]['content'][-1]['text'])
        self.assertEqual(tools, [])
