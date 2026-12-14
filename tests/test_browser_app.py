"""Offline integration of the local HTTP API, replayable progress and evidence."""
from importlib.util import find_spec
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response


@unittest.skipUnless(all(find_spec(name) for name in ('fastapi', 'httpx')), '安装 requirements-web.txt 后运行')
class BrowserTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.library = root / 'library'
        self.library.mkdir()
        self.doc = self.library / '退款.md'
        self.doc.write_text('验收合格起九个工作日内退回。', encoding='utf-8')

        def client():
            service = AgentService(data_root=root/'data', library_root=self.library)
            return TestClient(create_app(service), base_url='http://localhost',
                              headers={'X-Xinjue-Action': 'local'})
        self.client = client

    def test_coding_task_views_share_reports_and_guard_stop(self):
        from src.xinjue.application.coding_workspace import create_workspace, git
        from src.xinjue.application.coding_repair import run_repair
        from tests.test_coding_repair import reply
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import Mock

        root = self.library.parent
        source = root / "source"
        source.mkdir()
        git(source, "init", "-q")
        (source / "value.py").write_text("value = 0\n")
        git(source, "add", ".")
        git(source, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
        tasks = root / "tasks"
        task = create_workspace(source, "HEAD", tasks)
        tid = task["task_id"]
        (Path(task["workspace"]) / "value.py").write_text("value = 1\n")
        previous = run_repair(tid, tasks, "check", model=Mock(return_value=reply('{"blocked":"缺少规则"}')))
        started, release = Event(), Event()
        def model(*args, **kwargs):
            started.set()
            release.wait(30)
            return reply("done")
        app = create_app(AgentService(data_root=root/"data"), coding_task_root=tasks)
        url = "/api/coding/" + tid
        with TestClient(app, base_url="http://localhost") as client, ThreadPoolExecutor() as pool:
            active = pool.submit(run_repair, tid, tasks, "check", model=model)
            try:
                self.assertTrue(started.wait(10))
                self.assertEqual(client.get(url).json()["latest"]["action"], "model")
                saved = client.get(url, params={"repair_id":previous["repair_id"],"diff":"true"}).json()
                self.assertIn("+value = 1", saved["latest"]["diff"])
                self.assertEqual(client.post(url+"/stop").status_code, 403)
                self.assertEqual(client.post(url+"/stop",headers={"x-xinjue-action":"local"}).json()
                                 ["latest"]["status"], "stop_requested")
            finally:
                release.set()
            self.assertEqual(active.result()["status"], "stopped")

    def test_connected_document_commands_share_history_and_reset_document_context(self):
        from unittest.mock import Mock
        from src.xinjue.interfaces import connected_cli

        backend = Mock(scope='offline')
        backend.upload.return_value = {'id': 'file-offline'}
        backend.answer.return_value = {'answer': '九个工作日', 'finish_reason': 'stop'}
        with self.client() as c, patch('src.xinjue.models.deepseek_files.DeepSeekFiles', return_value=backend):
            sid = c.post('/api/sessions').json()['id']

            def request(path, body=None):
                url = '/api/' + path
                result = c.get(url) if body is None else c.post(url, json=body)
                result.raise_for_status()
                return result.json()

            commands = ['/document-select', str(self.doc), 'rich', '/documents',
                        '/document', str(self.doc), 'rich', '期限？',
                        '/document-new', str(self.doc), 'rich', '重新回答',
                        '/document-retry', str(self.doc), 'rich', '再试', '取消',
                        '/history', '/memory', '/search 期限', '/document-off', '/exit']
            output = io.StringIO()
            with (patch.object(connected_cli.LocalClient, 'request', side_effect=request),
                  patch('builtins.input', side_effect=commands), redirect_stdout(output)):
                connected_cli.main(['--session', sid])
            self.assertEqual(backend.answer.call_count, 2)
            self.assertEqual(backend.answer.call_args.kwargs['history'], [])
            self.assertEqual(backend.upload.call_count, 1)
            self.assertIn('已取消再次上传', output.getvalue())
            self.assertIn('文档：' + str(self.doc), output.getvalue())
            self.assertIsNone(request('sessions/' + sid)['document'])
            self.assertEqual(len(request('sessions/' + sid)['messages']), 4)

    def test_reconnect_read_report_and_restart(self):
        entered, release = Event(), Event()
        answers = iter([tool_response('read_file', {'path': self.doc.name}, 1),
                        response('九个工作日。')])

        def model(*args, **kwargs):
            entered.set()
            release.wait(5)
            return next(answers)

        with self.client() as c, patch.object(agent, 'chat', side_effect=model):
            sid = c.post('/api/sessions').json()['id']
            url = f'/api/sessions/{sid}'
            job = c.post(url+'/messages', json={'mode': 'work', 'text':'退款期限？'}).json()
            self.assertTrue(entered.wait(5))
            try:
                self.assertEqual(c.get(url).json()['job']['id'], job['id'])
                self.assertEqual(c.post(url+'/document',json={'path':None}).status_code,409)
            finally:
                release.set()
            self.assertIn('"done": true',c.get('/api/jobs/'+job['id']+'/events').text)
            view = c.get(url).json()
            self.assertEqual(view['messages'][-1]['text'],'九个工作日。')
            self.assertEqual(view['messages'][-1]['reads'][0]['path'],self.doc.name)
            source = url+'/source?message=1&item=0'
            self.assertIn('九个工作日',c.get(source).json()['text'])
            self.doc.write_text('新版',encoding='utf-8')
            self.assertEqual(c.get(source).status_code,409)
            self.assertEqual(c.get(url+'/reports/other.md').status_code,404)
        with self.client() as c:
            self.assertEqual(c.get(url).json()['messages'],view['messages'])
            self.assertEqual(c.post(url+'/document',json={'path':str(self.doc)}).json()['document'],str(self.doc))
            self.assertIsNone(c.post(url+'/document',json={'path':None}).json()['document'])

    def test_document_continuation_across_restart_and_repeated_cutoffs(self):
        from unittest.mock import Mock
        backend = Mock(scope='fixture')
        backend.upload.return_value = {'id': 'file-test'}
        backend.answer.side_effect = [
            {'answer': '甲', 'finish_reason': 'length'}, {'answer': '乙', 'finish_reason': 'length'},
            {'answer': '丙', 'finish_reason': 'stop'}]

        def submit(client, text, source=None):
            payload = {'text': text, 'mode': 'work', 'continue_from': source}
            reply = client.post(url + '/messages', json=payload)
            self.assertEqual(reply.status_code, 202, reply.text)
            job = reply.json()['id']
            client.get('/api/jobs/' + job + '/events')
            return client.get(url).json()

        with patch('src.xinjue.models.deepseek_files.DeepSeekFiles', return_value=backend):
            with self.client() as c:
                url = '/api/sessions/' + c.post('/api/sessions').json()['id']
                c.post(url + '/document', json={'path': str(self.doc)})
                first = submit(c, '总结')
                source = first['continue_from']
                self.assertEqual(source, first['messages'][-1]['turn_id'])
                self.assertEqual(first['messages'][-1]['status'], 'truncated')
                self.assertTrue(first['messages'][-1]['text'].startswith('甲'))
            with self.client() as c:
                self.assertEqual(c.get(url).json()['continue_from'], source)
                other = self.library / 'other.md'
                other.write_text('其他资料', encoding='utf-8')
                c.post(url + '/document', json={'path': str(other)})
                stale = {'text': '继续生成', 'mode': 'work', 'continue_from': source}
                self.assertEqual(c.post(url + '/messages', json=stale).status_code, 400)
                c.post(url + '/document', json={'path': str(self.doc)})
                self.doc.write_text('不同版本', encoding='utf-8')
                rejected = submit(c, '继续生成', source)
                self.assertEqual(rejected['messages'][-1]['status'], 'error')
                self.assertEqual(backend.answer.call_count, 1)
                self.doc.write_text('验收合格起九个工作日内退回。', encoding='utf-8')
                second = submit(c, '继续生成', source)
                self.assertEqual(second['messages'][-2]['continue_from'], source)
                self.assertNotEqual(second['continue_from'], source)
                self.assertEqual(c.post(url + '/messages', json=stale).status_code, 400)
                third = submit(c, '继续生成', second['continue_from'])
                self.assertIsNone(third['continue_from'])
                self.assertEqual(third['messages'][-1]['status'], 'completed')
                self.assertEqual(backend.answer.call_args.kwargs['history'], [
                    {'role': 'user', 'content': '总结'}, {'role': 'assistant', 'content': '甲乙'}])
                self.assertEqual(backend.upload.call_count, 1)

    def test_web_cli_history_survives_compression_and_reopen(self):
        from src.xinjue.interfaces.cli import main
        from src.xinjue.core.context_compression import SUMMARY_FIELDS

        original = '原始答复 ' + '正文。' * 2400
        data = self.library.parent / 'data'
        with self.client() as c:
            sid = c.post('/api/sessions').json()['id']
            url = '/api/sessions/' + sid
            replies = [tool_response('read_file', {'path': self.doc.name}, 1),
                       response(original), response('第二答')]
            with patch.object(agent, 'chat', side_effect=replies):
                for question in ('第一问', '第二问'):
                    job = c.post(url + '/messages', json={'mode': 'work', 'text': question}).json()
                    c.get('/api/jobs/' + job['id'] + '/events')
            before = c.get(url).json()['messages']
            turn = before[1]['turn_id']
            self.assertEqual(before[0]['turn_id'], turn)
            self.assertEqual(before[1]['text'], original)
            summary = {key: [] for key in SUMMARY_FIELDS}
            summary['pending'] = ['核对第三问']
            output = io.StringIO()
            with (patch('builtins.input', side_effect=['第三问', '/history', '/exit']), redirect_stdout(output),
                 patch.object(agent, 'chat', side_effect=[response(json.dumps(summary)), response('第三答')])):
                main(['--session', sid, '--data-root', str(data), '--input-budget-tokens', '20000',
                      '--context-goal-percent', '15', '--context-warn-percent', '20',
                      '--context-compress-percent', '25', '--context-retain-tokens', '200'])
            state = json.loads((data/'sessions'/sid/'state.json').read_text(encoding='utf-8'))
            self.assertTrue(state['summary'])
            self.assertNotIn(original, [m.get('content') for m in state['messages']])
            self.assertIn(original, output.getvalue())
            self.assertIn('第三答', output.getvalue())
            expected = ['第一问', original, '第二问', '第二答', '第三问', '第三答']
            self.assertEqual([m['text'] for m in c.get(url).json()['messages']], expected)
        with self.client() as c:
            self.assertEqual([m['text'] for m in c.get(url).json()['messages']], expected)
            self.assertEqual(c.get(url + '/source?turn=' + turn + '&item=0').json()['text'],
                             self.doc.read_text(encoding='utf-8'))
            self.assertEqual(c.get(url + '/source?turn=missing&item=0').status_code, 404)
            self.assertEqual(c.get(url).json()['messages'][:4], before)

    def test_cli_report_receipt_uses_turn_and_original_output(self):
        from src.xinjue.knowledge.documents import snapshot

        service = AgentService(data_root=self.library.parent/'data', library_root=self.library,
                               output_root=self.library.parent/'CLI 报告', review_reports=False)
        self.addCleanup(service.close)
        session = service.open_session()
        ref = {'path': self.doc.name, 'start_line': 1, 'end_line': 1,
               'sha256': snapshot(self.library, self.doc.name)[1]}
        name = '退款 说明.md'
        replies = [tool_response('read_file', {'path': self.doc.name}, 1),
                   tool_response('save_report', {'filename': name, 'content': '## 结论\\n九个工作日', 'sources': [ref]}, 2),
                   response('已保存。')]
        with patch.object(agent, 'chat', side_effect=replies):
            result = service.send_message('生成报告')
        self.assertEqual(result.status, 'completed')
        service.close()
        url = '/api/sessions/' + session.session_id
        with self.client() as c:
            self.assertEqual(c.get(url).json()['messages'][-1]['reports'], [name])
            download = url + '/reports/' + name
            self.assertIn('九个工作日', c.get(download, params={'turn': result.run_id}).text)
            self.assertEqual(c.get(download, params={'turn': 'missing'}).status_code, 404)

    def test_rename_trash_restore_across_entry_points(self):
        with self.client() as c, patch.object(agent, 'chat', return_value=response('原答')):
            sid = c.post('/api/sessions').json()['id']
            url = '/api/sessions/' + sid
            job = c.post(url+'/messages', json={'mode': 'work', 'text':'unique_memory_token'}).json()
            c.get('/api/jobs/'+job['id']+'/events')
            self.assertEqual(c.post(url+'/rename',json={'title':'合同 审阅'}).status_code,200)
            self.assertEqual(c.get('/api/sessions').json()[0]['title'],'合同 审阅')
            self.assertEqual(c.post(url+'/trash').status_code,200)
            self.assertEqual(c.get('/api/sessions').json(),[])
            self.assertEqual(c.get('/api/trash').json()[0]['session_id'],sid)
            self.assertEqual(c.get(url).status_code,400)
        other = AgentService(data_root=self.library.parent/'data')
        self.addCleanup(other.close)
        self.assertFalse(other.search('unique_memory_token'))
        other.manage_session(sid, 'restore')
        self.assertEqual(other.sessions()[0]['title'],'合同 审阅')
        self.assertTrue(other.search('unique_memory_token'))
        with self.client() as c:
            self.assertEqual(c.get('/api/trash').json(),[])
            self.assertEqual(c.get(url).json()['messages'][-1]['text'],'原答')
            # Viewing history leaves the writer lock available to the CLI.
            other.manage_session(sid, 'trash')
            self.assertEqual(c.get(url).status_code, 400)

    def test_other_session_reads_during_active_turn(self):
        from src.xinjue.knowledge.documents import snapshot
        from urllib.parse import quote

        entered, release = Event(), Event()
        def slow_model(*args, **kwargs):
            entered.set()
            release.wait(10)
            return response('A 已完成')

        with TemporaryDirectory() as external:
            root = Path(external)
            library = root / '历史 资料'
            library.mkdir()
            source = library / self.doc.name
            source.write_text('B 的原文', encoding='utf-8')
            output = root / '历史 报告'
            output.mkdir()
            report = output / '会话 B.md'
            report.write_text('B 的报告', encoding='utf-8')
            cli = AgentService(data_root=self.library.parent/'data', library_root=library, output_root=output)
            self.addCleanup(cli.close)
            b = cli.open_session()
            ref = {'path':source.name, 'sha256':snapshot(library,source.name)[1], 'start_line':1, 'end_line':1}
            legacy = {'run_id': None, 'messages': [{'role':'assistant', 'text':'B 的回答', 'reads':[ref], 'reports':[report.name]}]}
            (b.directory/'browser-history.json').write_text(json.dumps(legacy), encoding='utf-8')
            state_file = b.directory / 'state.json'
            before = (state_file.read_bytes(), state_file.stat().st_mtime_ns)
            url = '/api/sessions/' + b.session_id
            with self.client() as c, patch.object(agent, 'chat', side_effect=slow_model):
                a = '/api/sessions/' + c.post('/api/sessions').json()['id']
                job = c.post(a+'/messages',json={'mode': 'work', 'text':'A 的问题'}).json()
                self.assertTrue(entered.wait(5))
                try:
                    view = c.get(url)
                    self.assertEqual(view.status_code,200)
                    self.assertEqual(view.json()['messages'][0]['text'],'B 的回答')
                    self.assertIsNone(view.json()['job'])
                    self.assertEqual(c.get(url+'/source?message=0&item=0').json()['text'],'B 的原文')
                    self.assertEqual(c.get(url+'/reports/'+report.name).text,'B 的报告')
                    self.assertEqual(c.get(url+'/reports/其他.md').status_code,404)
                    self.assertEqual(c.get(a).json()['job']['id'], job['id'])
                    source.write_text('修订', encoding='utf-8')
                    self.assertEqual(c.get(url+'/source?message=0&item=0').status_code,409)
                    self.assertEqual((state_file.read_bytes(),state_file.stat().st_mtime_ns),before)
                finally:
                    release.set()
                c.get('/api/jobs/'+job['id']+'/events')
                self.assertEqual(c.get(a).json()['messages'][-1]['text'],'A 已完成')
                cli.close()
                # A later write activates B with the web server's different library binding.
                self.assertEqual(c.post(url+'/document',json={'path':None}).status_code,200)
                source.write_text('B 的原文', encoding='utf-8')
                self.assertEqual(c.get(url+'/source?message=0&item=0').json()['text'],'B 的原文')
                download = url+'/reports/'+quote(report.name)
                self.assertEqual(c.get(download+'?message=0').text,'B 的报告')
                self.assertEqual(c.get(download+'?message=1').status_code,404)
                self.assertNotEqual(c.get(url+'/reports/..%2Fstate.json').status_code,200)

    def test_missing_legacy_binding_never_uses_a_new_directory(self):
        from src.xinjue.knowledge.documents import snapshot

        data = self.library.parent / 'data'
        old = AgentService(session_root=data/'sessions')
        try:
            session = old.open_session()
            ref = {'path': self.doc.name, 'start_line': 1, 'end_line': 1,
                   'sha256': snapshot(self.library, self.doc.name)[1]}
            row = {'role': 'assistant', 'text': '历史回答', 'reads': [ref], 'reports': ['旧报告.md']}
            path = session.directory / 'browser-history.json'
            path.write_text(json.dumps({'run_id': None, 'messages': [row]}), encoding='utf-8')
            output = session.directory / 'outputs'
            output.mkdir()
            (output/'旧报告.md').write_text('同名新报告', encoding='utf-8')
        finally:
            old.close()
        url = '/api/sessions/' + session.session_id
        with self.client() as c:
            self.assertEqual(c.post(url + '/document', json={'path': None}).status_code, 200)
            self.assertEqual(c.get(url + '/source?message=0&item=0').status_code, 404)
            self.assertEqual(c.get(url + '/reports/旧报告.md?message=0').status_code, 404)

    def test_local_action_and_input_validation(self):
        with self.client() as c:
            self.assertEqual(c.post('/api/sessions', headers={'X-Xinjue-Action':''}).status_code,403)
            sid = c.post('/api/sessions').json()['id']
            self.assertEqual(c.post(f'/api/sessions/{sid}/messages',json={'mode': 'work', 'text':' '}).status_code,400)
            self.assertEqual(c.get('/api/sessions',headers={'Host':'example.com'}).status_code,400)
