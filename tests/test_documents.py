"""资料检索、引用验证、报告保存与服务闭环。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from src.xinjue.knowledge.documents import search_documents, snapshot
from src.xinjue.tools.registry import create_registry, execute_tool
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from tests.test_session_memory import response


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.library = self.base/'library'
        self.library.mkdir()
        (self.library/'a.md').write_text('# 记忆\n\n长期记忆保留跨会话信息。\n', encoding='utf-8')
        (self.library/'b.txt').write_text('轨迹保存本次会话。\n', encoding='utf-8')
        self.registry = create_registry(self.library, self.base/'outputs')

    def execute(self, name, args):
        return execute_tool(name, json.dumps(args, ensure_ascii=False), registry=self.registry)

    def source(self):
        result = self.execute('read_file', {'path': 'a.md'})
        return {key: result[key] for key in ('path', 'start_line', 'end_line', 'sha256')}

    def test_search_context_and_modes(self):
        result = search_documents(self.library, ['长期', '记忆'], mode='all', limit=1)
        hit = result['matches'][0]
        self.assertEqual(hit['heading'], '记忆')
        self.assertEqual(hit['match_line'], 3)
        self.assertEqual(hit['sha256'], snapshot(self.library, 'a.md')[1])
        self.assertTrue(result['scan_complete'])
        self.assertFalse(search_documents(self.library, ['不存在'])['matches'])
        page = search_documents(self.library, ['记忆'], limit=1)
        self.assertTrue(page['has_more'])
        self.assertEqual(search_documents(self.library, ['记忆'], offset=page['next_offset'])['matches'][0]['match_line'], 3)

    def test_bad_encoding_and_oversized_line_are_explicit(self):
        (self.library/'bad.txt').write_bytes(b'\xff')
        (self.library/'large.txt').write_bytes(b'x' * (1024*1024+1))
        result = search_documents(self.library, ['记忆'])
        self.assertFalse(result['scan_complete'])
        self.assertEqual(result['error_count'], 2)
        self.assertFalse(self.execute('read_file', {'path': 'large.txt'})['ok'])

    def test_large_text_search_and_receipt_use_same_streamed_lines(self):
        import hashlib
        from src.xinjue.knowledge.reading import inspect_documents, read_document
        from src.xinjue.tools.read_file import read_file

        path = self.library / "annual.md"
        # CRLF crosses the first 64 KiB boundary; UTF-8 BOM and Unicode line separators count correctly.
        data = b"\xef\xbb\xbf" + b"a" * 65532 + b"\r\n" + (("ordinary text" * 50 + "\n") * 1700).encode()
        data += "末行前\u2028营业收入 229.90 亿元\n尾行".encode()
        path.write_bytes(data)
        hit = search_documents(self.library, ["营业收入"], path=path.name)["matches"][0]
        self.assertEqual(hit["match_line"], 1703)
        self.assertEqual(hit["sha256"], hashlib.sha256(data).hexdigest())
        excerpt = read_file(path.name, hit["start_line"], 3, root=self.library, expected_sha256=hit["sha256"])
        self.assertEqual(excerpt["content"], hit["content"])
        scale = inspect_documents(self.library, [path.name])["entries"][0]
        self.assertEqual(scale["lines"], 1704)
        self.assertEqual(scale["strategy"], "search")
        self.assertFalse(read_document(self.library, path.name)["ok"])
        path.write_bytes(data + b"!")
        with self.assertRaisesRegex(ValueError, "版本"):
            read_file(path.name, root=self.library, expected_sha256=hit["sha256"])

    def test_save_protects_sources_and_existing_output(self):
        source = self.source()
        args = {'filename': '报告.md', 'content': '# 结论\n长期记忆跨会话保存。', 'sources': [source]}
        result = self.execute('save_report', args)
        self.assertTrue(result['ok'], result)
        saved = Path(result['path']).read_text(encoding='utf-8')
        self.assertIn(source['sha256'], saved)
        self.assertFalse(self.execute('save_report', args)['ok'])
        self.assertEqual(Path(result['path']).read_text(encoding='utf-8'), saved)
        for filename in ('../escape.md', 'NUL.md', 'sub/report.md'):
            self.assertFalse(self.execute('save_report', dict(args, filename=filename))['ok'])
        (self.library/'a.md').write_text('已更新', encoding='utf-8')
        self.assertFalse(self.execute('save_report', dict(args, filename='new.md'))['ok'])
        self.assertFalse((self.base/'outputs'/'new.md').exists())

    def test_source_validation_and_instance_isolation(self):
        source = self.source()
        source['end_line'] = 999
        self.assertFalse(self.execute('save_report', {'filename': 'bad.md', 'content': 'x', 'sources': [source]})['ok'])
        with self.assertRaises(ValueError):
            create_registry(self.library, self.library/'outputs')
        other = self.base/'other'
        other.mkdir()
        registry = create_registry(other, self.base/'other_outputs')
        self.assertFalse(execute_tool('read_file', '{"path":"a.md"}', registry=registry)['ok'])
        self.assertTrue(self.execute('read_file', {'path': 'a.md'})['ok'])

    def test_end_to_end_search_read_save(self):
        service = AgentService(review_reports=False, session_root=self.base/'sessions', runs_root=self.base/'runs',
                               library_root=self.library, output_root=self.base/'reports')
        step = 0
        def fake_chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            if step == 1:
                name, args = 'search_documents', {'keywords': ['长期']}
            elif step == 2:
                found = json.loads(messages[-1]['content'])['matches'][0]
                name, args = 'read_file', {'path': found['path'], 'start_line': found['start_line']}
            elif step == 3:
                read = json.loads(messages[-1]['content'])
                source = {k: read[k] for k in ('path', 'start_line', 'end_line', 'sha256')}
                name, args = 'save_report', {'filename': 'test.md', 'content': '# 结论\n长期记忆跨会话保存。[a.md:3]', 'sources': [source]}
            else:
                self.assertTrue(json.loads(messages[-1]['content'])['ok'])
                return response('报告已保存')
            call = SimpleNamespace(id=f'c{step}', function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))
            result = response(calls=[call], reason='tool_calls')
            result.message.model_dump.return_value = {'role': 'assistant', 'tool_calls': [
                {'id': call.id, 'type': 'function', 'function': {'name': name, 'arguments': call.function.arguments}}]}
            return result
        try:
            service.open_session()
            with patch.object(agent, 'chat', side_effect=fake_chat):
                result = service.send_message('找到长期记忆资料并保存 Markdown 报告')
            self.assertEqual(result.status, 'completed', result)
            self.assertEqual(step, 4)
            self.assertTrue((self.base/'reports'/'test.md').is_file())
            self.assertEqual((self.library/'a.md').read_text(encoding='utf-8'), '# 记忆\n\n长期记忆保留跨会话信息。\n')
        finally:
            service.close()

    def test_model_cannot_override_bound_roots_or_scan_limits(self):
        self.assertFalse(self.execute('read_file', {'path': 'a.md', 'root': str(self.base)})['ok'])
        self.assertFalse(self.execute('list_files', {'scan_limit': 999999})['ok'])

    def test_invalid_search_and_missing_sources(self):
        for args in ({'keywords': []}, {'keywords': ['x'], 'mode': 'regex'},
                     {'keywords': ['x'], 'offset': True}, {'keywords': ['x'], 'path': '..'}):
            self.assertFalse(self.execute('search_documents', args)['ok'])
        self.assertFalse(self.execute('save_report', {'filename': 'empty.md', 'content': 'x', 'sources': []})['ok'])
