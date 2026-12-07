"""统一数据目录、会话隔离与旧数据恢复。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from src.xinjue.application.service import AgentService
from src.xinjue.storage.session_memory import Session
from src.xinjue.tools.registry import execute_tool
from src.xinjue.core import agent
from tests.test_session_memory import response


class StorageLayoutTests(unittest.TestCase):
    def test_isolation_and_restore_configuration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root/'library'
            library.mkdir()
            (library/'note.txt').write_text('证据', encoding='utf-8')
            service = AgentService(data_root=root/'data', library_root=library)
            try:
                first = service.open_session().session_id
                paths = service.storage_paths()
                read = execute_tool('read_file', '{"path":"note.txt"}', registry=service.tool_registry)
                args = {'filename': 'same.md', 'content': '报告', 'sources': [
                    {k: read[k] for k in ('path', 'start_line', 'end_line', 'sha256')}]}
                saved1 = execute_tool('save_report', json.dumps(args), registry=service.tool_registry)
                with patch.object(agent, 'chat', return_value=response('正常')):
                    turn = service.send_message('你好')
                self.assertEqual(turn.trace_path.parent, root/'data'/'sessions'/first/'runs')
                second = service.open_session().session_id
                saved2 = execute_tool('save_report', json.dumps(args), registry=service.tool_registry)
                self.assertTrue(saved1['ok'])
                self.assertTrue(saved2['ok'])
                self.assertNotEqual(saved1['path'], saved2['path'])
                self.assertNotEqual(first, second)
            finally:
                service.close()
            resumed = AgentService(data_root=root/'data')
            try:
                resumed.open_session(first)
                self.assertEqual(resumed.storage_paths(), paths)
            finally:
                resumed.close()

    def test_legacy_session_restored_in_place(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = Session(root=root/'legacy')
            sid = old.session_id
            old.close()
            service = AgentService(data_root=root/'data', legacy_root=root/'legacy')
            try:
                self.assertTrue(service.sessions()[0]['legacy'])
                service.open_session(sid)
                self.assertEqual(service.session.directory, root/'legacy'/sid)
                self.assertEqual(service.runs_root, root/'legacy'/sid/'runs')
                self.assertFalse((root/'data'/'sessions'/sid).exists())
            finally:
                service.close()

    def test_ambiguous_configuration_rejected(self):
        with self.assertRaises(ValueError):
            AgentService(data_root='data', session_root='sessions')
