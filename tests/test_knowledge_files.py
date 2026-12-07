"""文本资料发现、边界和工具循环的离线验证。"""
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.xinjue.knowledge.files import TextLibrary, resolve_path
from src.xinjue.tools.registry import execute_tool
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from tests.test_session_memory import response


class KnowledgeFilesTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'workspace'
        self.root.mkdir()
        (self.root / 'notes').mkdir()
        (self.root / '记忆.md').write_text('会话轨迹\n长期记忆\n', encoding='utf-8')
        (self.root / 'notes' / '记忆.txt').write_text('另一份资料', encoding='utf-8')
        (self.root / 'ignore.pdf').write_bytes(b'not text')
        self.library = TextLibrary(self.root)

    def test_discovery_filter_and_pagination(self):
        first = self.library.list_files(limit=1)
        second = self.library.list_files(offset=first['next_offset'], limit=1)
        self.assertEqual([first['entries'][0]['path'], second['entries'][0]['path']],
                         ['notes', '记忆.md'])
        self.assertFalse(second['has_more'])
        results = self.library.list_files(name_contains='记忆', recursive=True)
        self.assertEqual([x['path'] for x in results['entries']], ['notes/记忆.txt', '记忆.md'])
        self.assertTrue(results['scan_complete'])
        self.assertEqual(self.library.list_files(name_contains='不存在')['entries'], [])

    def test_incomplete_scan_is_explicit(self):
        result = self.library.list_files(recursive=True, scan_limit=1)
        self.assertFalse(result['scan_complete'])
        self.assertEqual(result['scanned_entries'], 1)

    def test_boundary_and_arguments(self):
        for path in ('../outside', str(self.root.resolve()), 'C:relative', ''):
            with self.subTest(path=path), self.assertRaises(ValueError):
                resolve_path(self.root, path)
        for kwargs in ({'offset': True}, {'limit': 0}, {'recursive': 'yes'}, {'name_contains': 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.library.list_files(**kwargs)
        self.assertFalse(execute_tool('list_files', '{"offset": -1}')['ok'])

    def test_links_are_skipped_and_escape_rejected(self):
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        link = self.root / 'escape'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('当前环境不允许创建符号链接')
        self.assertEqual(self.library.list_files(recursive=True)['skipped_links'], 1)
        with self.assertRaises(ValueError):
            resolve_path(self.root, 'escape/secret.txt')

    def test_model_can_discover_then_read(self):
        listing = importlib.import_module('src.xinjue.tools.list_files')
        reading = importlib.import_module('src.xinjue.tools.read_file')
        def call(identifier, name, args):
            return SimpleNamespace(id=identifier, function=SimpleNamespace(
                name=name, arguments=json.dumps(args, ensure_ascii=False)))
        first = response(calls=[call('list1', 'list_files', {'name_contains': '记忆'})], reason='tool_calls')
        first.message.model_dump.return_value = {'role': 'assistant', 'tool_calls': [
            {'id': 'list1', 'type': 'function', 'function': {'name': 'list_files', 'arguments': '{"name_contains":"记忆"}'}}]}
        second = response(calls=[call('read1', 'read_file', {'path': '记忆.md'})], reason='tool_calls')
        second.message.model_dump.return_value = {'role': 'assistant', 'tool_calls': [
            {'id': 'read1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{"path":"记忆.md"}'}}]}
        service = AgentService(session_root=Path(self.temp.name)/'sessions', runs_root=Path(self.temp.name)/'runs')
        try:
            service.open_session()
            with patch.object(listing, 'PROJECT_ROOT', Path(self.temp.name)), patch.object(reading, 'WORKSPACE_ROOT', self.root), patch.object(agent, 'chat', side_effect=[first, second, response('读取完成')]):
                result = service.send_message('找到并读取记忆资料')
            self.assertEqual(result.status, 'completed')
            results = [json.loads(m['content']) for m in service.session.messages if m['role'] == 'tool']
            self.assertEqual(results[0]['entries'][0]['path'], '记忆.md')
            self.assertIn('2: 长期记忆', results[1]['content'])
        finally:
            service.close()
