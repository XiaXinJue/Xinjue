"""仅用临时快照验证历史接口，不扫描现有日志、不调用云端。"""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch
from src.xinjue.storage.context_archive import ContextArchive, encoded
from src.xinjue.core.context_policy import DEFAULT_POLICY
from src.xinjue.core.context_window import ContextWindow
from src.xinjue.core.context_compression import compress_history, SUMMARY_FIELDS
from src.xinjue.core.context_recovery import TaskContext
from src.xinjue.models.profile import ModelProfile
from src.xinjue.models.token_count import TokenCounter
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from tests.test_session_memory import response
from tests.test_adaptive_reading import tool_response


class ContextArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = ContextArchive(self.root/'session')
        self.messages = [{'role': 'system', 'content': '固定规则'},
                         {'role': 'user', 'content': '请保留例外条件，路径a.md'},
                         {'role': 'assistant', 'content': '这是未核验的旧判断。'*600}]
        self.receipt = self.archive.create(self.messages, [], {'model': 'test'})
        self.ident = self.receipt['snapshot_id']

    def test_snapshot_dedup_and_integrity(self):
        path = self.archive.root/(self.ident+'.json')
        before = path.read_bytes()
        self.assertEqual(self.receipt, self.archive.create(self.messages, [], {'model': 'test'}))
        self.assertEqual(path.read_bytes(), before)
        value = json.loads(before)
        value['payload']['messages'][1]['content'] = '损坏'
        path.write_text(json.dumps(value), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.archive.read(self.ident, 'M000002')
        with self.assertRaises(ValueError):
            self.archive.create(self.messages, [], {'model': 'test'})

    def test_paged_read_roundtrips_exact_message_and_marks_role(self):
        pieces, offset = [], 0
        while True:
            page = self.archive.read(self.ident, 'M000003', char_offset=offset, max_chars=8000, max_result_bytes=1800)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode('utf-8')), 1800)
            self.assertEqual(page['kind'], 'model_output_unverified')
            pieces.append(page['content'])
            if not page['has_more']:
                break
            self.assertGreater(page['next_char_offset'], offset)
            offset = page['next_char_offset']
        self.assertEqual(''.join(pieces), encoded(self.messages[2]))
        self.assertEqual(page['previous_message_id'], 'M000002')

    def test_catalog_search_filters_and_bounded_results(self):
        catalog = self.archive.search()
        self.assertEqual(catalog['snapshots'][0]['snapshot_id'], self.ident)
        found = self.archive.search('例外', role='user')
        self.assertEqual(found['scope'], 'single_snapshot_only')
        self.assertEqual(found['matches'][0]['message_id'], 'M000002')
        self.assertEqual(self.archive.search('例外', role='assistant')['matches'], [])
        with self.assertRaises(ValueError):
            self.archive.read(self.ident, 'M000002', max_result_bytes=5)
        with self.assertRaises(ValueError):
            self.archive.search('例外', max_result_bytes=5)

    def test_search_excerpt_uses_original_unicode_offsets(self):
        for prefix, target, query in [('ß'*500, 'TARGET', 'target'),
                                      ('İ'*500, 'Straße', 'STRASSE'),
                                      ('前文'*500, 'ﬃ', 'FI')]:
            with self.subTest(query=query):
                message = {'role': 'user', 'content': prefix + target + 'z'*500}
                receipt = self.archive.create([message], [], {'model': 'test'})
                result = self.archive.search(query, snapshot_id=receipt['snapshot_id'])
                self.assertEqual(len(result['matches']), 1)
                match = result['matches'][0]
                self.assertEqual(match['message_id'], 'M000001')
                text = encoded(message)
                start = text.index(target)
                self.assertEqual(match['excerpt'], text[max(0, start-80):start+320])
                self.assertIn(target, match['excerpt'])

    def test_other_sessions_and_path_traversal_are_rejected(self):
        other = ContextArchive(self.root/'other')
        with self.assertRaises(ValueError):
            other.read(self.ident, 'M000002')
        for ident in ('../outside', 'C:/secret', self.ident+'/..'):
            with self.assertRaises(ValueError):
                self.archive.read(ident, 'M000002')
        for message_id in ('M000000', 'M999999', '../file'):
            with self.assertRaises(ValueError):
                self.archive.read(self.ident, message_id)

    def test_archive_failure_stops_recovery_without_mutation(self):
        messages = self.messages + [{'role': 'assistant', 'content': '过程'*20000}]
        original = copy.deepcopy(messages)
        with patch.object(agent, 'chat') as chat:
            with self.assertRaises(OSError):
                agent.run_turn(messages, Mock(), context_policy=replace(DEFAULT_POLICY, input_tokens=6000, headroom_tokens=500),
                               archive_context=Mock(side_effect=OSError('disk full')))
            chat.assert_not_called()
        self.assertEqual(messages, original)

    def test_summary_fact_requires_real_in_range_history_reference(self):
        messages = self.messages + [{'role': 'user', 'content': '继续'}, {'role': 'assistant', 'content': '待核实'}]
        policy = replace(DEFAULT_POLICY, input_tokens=12000, headroom_tokens=500, retain_tokens=150)
        window = ContextWindow(policy, TokenCounter(ModelProfile()), 1000000)
        receipt = self.archive.create(messages, [], {'model': 'test'})
        def archive(history, tools):
            return self.archive.create(history, tools, {'model': 'test'})
        for reference, expected in [('没有历史来源', 'invalid_summary_history_reference'),
                                    (f"H:{receipt['snapshot_id']}:M999999", 'invalid_summary_history_reference'),
                                    (f"H:{receipt['snapshot_id']}:M000002", 'completed')]:
            summary = {k: [] for k in SUMMARY_FIELDS}
            summary['facts_with_sources'] = ['用户要求保留例外 '+reference]
            ledger = TaskContext()
            ledger.capture(messages)
            _, reason = compress_history(messages, [], Mock(), policy=policy, window=window, ledger=ledger,
                archive_context=archive, chat_fn=Mock(return_value=response(json.dumps(summary))))
            self.assertEqual(reason, expected)

    def test_model_can_discover_search_and_read_archive_after_recovery(self):
        policy = replace(DEFAULT_POLICY, input_tokens=7000, headroom_tokens=500)
        service = AgentService(data_root=self.root/'data', review_reports=False, context_policy=policy)
        self.addCleanup(service.close)
        session = service.open_session()
        session.checkpoint(session.messages + self.messages[1:] + [{'role': 'assistant', 'content': '过程'*20000}])
        session.save()
        step = 0
        def chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            if step == 1:
                return tool_response('enable_tools', {'names': ['search_context_history']}, step)
            if step == 2:
                return tool_response('search_context_history', {'query': '例外', 'role': 'user'}, step)
            if step == 3:
                found = json.loads(messages[-1]['content'])
                self.assertTrue(found['ok'])
                return tool_response('read_context_history', {'snapshot_id': found['snapshot_id'],
                    'message_id': found['matches'][0]['message_id']}, step)
            read = json.loads(messages[-1]['content'])
            self.assertEqual(read['kind'], 'user_statement')
            self.assertIn('例外', read['content'])
            return response('已查回原始要求')
        with patch.object(agent, 'chat', side_effect=chat):
            result = service.send_message('继续调查')
        self.assertEqual(result.status, 'completed', result)
        self.assertTrue(list((session.directory/'context_archive').glob('*.json')))

    def test_history_tools_after_compression_with_recovery_disabled(self):
        policy = replace(DEFAULT_POLICY, recovery_enabled=False, input_tokens=20000,
                         headroom_tokens=500, retain_tokens=1)
        service = AgentService(data_root=self.root/'disabled', review_reports=False, context_policy=policy)
        self.addCleanup(service.close)
        session = service.open_session()
        marker = '待压缩的旧助手过程' * 500
        session.checkpoint(session.messages + [self.messages[1], {'role': 'assistant', 'content': marker}])
        session.save()
        check = ContextWindow.check
        def pressure(window, messages, tools, **kwargs):
            result = check(window, messages, tools, **kwargs)
            # 只模拟主请求超预算；摘要和压缩后的预算检查使用真实实现。
            if not kwargs.get('target') and kwargs.get('output') is None and any(m.get('content') == marker for m in messages):
                result = dict(result, allowed=False, occupancy=1.1)
            return result
        step, summaries = 0, []
        def chat(messages, tools, max_output_tokens, **kwargs):
            nonlocal step
            if kwargs.get('tool_choice') == 'none':
                archive = ContextArchive(session.directory)
                ident = archive.search()['snapshots'][0]['snapshot_id']
                summary = {k: [] for k in SUMMARY_FIELDS}
                summary['facts_with_sources'] = [f'保留例外条件 H:{ident}:M000002']
                summaries.append(ident)
                return response(json.dumps(summary))
            step += 1
            names = {t['function']['name'] for t in tools}
            if step == 1:
                self.assertEqual(len(summaries), 1)
                self.assertFalse(any(m.get('content') == marker for m in messages))
                self.assertNotIn('read_context_history', names)
                self.assertIn('read_context_history', json.dumps(tools))
                return tool_response('enable_tools', {'names': ['read_context_history']}, step)
            if step == 2:
                self.assertTrue({'read_context_history', 'search_context_history'} <= names)
                return tool_response('search_context_history', {'query': '例外', 'snapshot_id': summaries[0], 'role': 'user'}, step)
            if step == 3:
                found = json.loads(messages[-1]['content'])
                self.assertTrue(found['ok'])
                return tool_response('read_context_history', {'snapshot_id': found['snapshot_id'], 'message_id': found['matches'][0]['message_id']}, step)
            read = json.loads(messages[-1]['content'])
            self.assertEqual(read['content'], encoded(self.messages[1]))
            return response('已核对原话')
        with patch.object(ContextWindow, 'check', pressure), patch.object(agent, 'chat', side_effect=chat):
            result = service.send_message('继续调查')
        self.assertEqual(result.status, 'completed', result)
        self.assertEqual(step, 4)
        self.assertEqual(len(summaries), 1)
