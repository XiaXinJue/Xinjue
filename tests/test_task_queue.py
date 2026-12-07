"""Offline end-to-end checks for session queues, restart and shared retrieval."""
import io
import json
import os
import socket
import unittest
from contextlib import redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.knowledge.documents import snapshot
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response


def user_question(messages):
    return next(row['content'] for row in reversed(messages) if row['role'] == 'user')


@unittest.skipUnless(all(find_spec(name) for name in ('fastapi', 'httpx', 'uvicorn')), '需要网页依赖')
class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'

    def client(self, **config):
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app
        app = create_app(AgentService(data_root=self.data, review_reports=False, **config))
        return TestClient(app, base_url='http://localhost', headers={'X-Xinjue-Action': 'local'})

    def seed(self, label):
        library = self.root / ('资料 ' + label)
        library.mkdir()
        (library/'合同.md').write_text(label + ' 原文', encoding='utf-8')
        service = AgentService(data_root=self.data, library_root=library)
        try:
            return service.open_session().session_id, snapshot(library, '合同.md')[1]
        finally:
            service.close()

    def submit(self, client, sid, prompt):
        reply = client.post(f'/api/sessions/{sid}/messages', json={'mode': 'work', 'text': prompt})
        self.assertEqual(reply.status_code, 202, reply.text)
        return reply.json()['id']

    def wait(self, client, jid, expected='completed'):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            job = client.get('/api/jobs/' + jid).json()
            if job['done']:
                self.assertEqual(job['status'], expected, job)
                return
            sleep(.02)
        self.fail('任务未按时结束：' + jid)

    def test_parallel_answers_fifo_and_receipts(self):
        a, hash_a = self.seed('A')
        b, hash_b = self.seed('B')
        entered, release = Event(), Event()
        calls = {'A': 0, 'B': 0}
        follow_input = []

        def model(messages, **kwargs):
            question = user_question(messages)
            if question == '追问':
                follow_input.extend(messages)
                return response('追问答复')
            label = question
            calls[label] += 1
            if calls[label] == 1:
                if label == 'A':
                    entered.set()
                    if not release.wait(10):
                        raise RuntimeError('测试超时')
                return tool_response('read_file', {'path': '合同.md'}, 1)
            if calls[label] == 2:
                ref = {'path': '合同.md', 'start_line': 1, 'end_line': 1,
                       'sha256': hash_a if label == 'A' else hash_b}
                return tool_response('save_report', {'filename': '同名 报告.md', 'content': '## 结论\\n'+label+' 结论',
                                                      'sources': [ref]}, 2)
            return response('已保存')

        with self.client() as c, patch.object(agent, 'chat', side_effect=model):
            first = self.submit(c, a, 'A')
            try:
                self.assertTrue(entered.wait(5))
                follow = self.submit(c, a, '追问')
                self.assertEqual(c.get('/api/jobs/'+follow).json()['status'], 'queued')
                rows = c.get('/api/sessions/'+a).json()
                self.assertEqual([job['id'] for job in rows['jobs']], [first, follow])
                self.assertEqual([m['text'] for m in rows['messages']], ['A', '追问'])
                self.assertEqual(c.post('/api/sessions/'+a+'/document', json={'path': None}).status_code, 409)
                other = self.submit(c, b, 'B')
                self.wait(c, other)
                self.assertEqual(c.get('/api/jobs/'+first).json()['status'], 'running')
                self.assertFalse(follow_input)
            finally:
                release.set()
            self.wait(c, follow)
            self.assertTrue(any('A 结论' in m.get('content', '') for m in follow_input if m.get('content')))
        with self.client() as c:
            for sid, jid, label in ((a, first, 'A'), (b, other, 'B')):
                url = '/api/sessions/' + sid
                rows = c.get(url).json()['messages']
                self.assertEqual([m['turn_id'] for m in rows], [first, first, follow, follow] if sid == a else [other, other])
                self.assertEqual(c.get(url+'/source', params={'turn': jid, 'item': 0}).json()['text'], label+' 原文')
                report = url+'/reports/同名 报告.md'
                self.assertIn(label+' 结论', c.get(report, params={'turn': jid}).text)
                self.assertEqual(c.get(report, params={'turn': other if sid == a else first}).status_code, 404)

    def test_full_pool_failure_releases_slot_while_b_runs(self):
        entered = {label: Event() for label in 'ABC'}
        release = {label: Event() for label in 'AB'}

        def model(messages, **kwargs):
            label = user_question(messages)
            entered[label].set()
            if label in release:
                release[label].wait(10)
            if label == 'A':
                raise ValueError('模拟模型失败')
            return response(label+' 完成')

        with self.client() as c, patch.object(agent, 'chat', side_effect=model):
            def new():
                return c.post('/api/sessions').json()['id']
            try:
                ja = self.submit(c, new(), 'A')
                self.assertTrue(entered['A'].wait(5))
                jb = self.submit(c, new(), 'B')
                self.assertTrue(entered['B'].wait(5))
                sc = new()
                jc = self.submit(c, sc, 'C')
                self.assertEqual(c.get('/api/sessions/'+sc).json()['job']['stage'], '排队中')
                self.assertFalse(entered['C'].is_set())
                release['A'].set()
                self.wait(c, ja, 'error')
                self.wait(c, jc)
                self.assertEqual(c.get('/api/jobs/'+jb).json()['status'], 'running')
            finally:
                for gate in release.values():
                    gate.set()

    def test_shared_bge_serializes_vectors_only(self):
        from src.xinjue.application.semantic_index import ImportedRetriever
        from src.xinjue.knowledge.semantic import build_index
        from src.xinjue.models.local_embeddings import LocalBGE

        library = self.root / '资料'
        library.mkdir()
        (library / '条款.md').write_text('甲乙条款', encoding='utf-8')
        (self.root/'xinjue_revision.txt').write_text('test')
        python = self.root/'python.exe'
        python.touch()
        backend = LocalBGE(self.root, python)
        self.addCleanup(backend.close)
        vector = [1.0] + [0.0] * 1023
        indexer = SimpleNamespace(identity=backend.identity, embed=lambda batch: [vector for _ in batch])
        retriever = ImportedRetriever(build_index(library, indexer), backend)
        retriever.hybrid, retriever.method = True, 'hybrid_local'

        writes = []
        first, second, release = Event(), Event(), Event()
        incoming = Queue()
        def write(line):
            writes.append(json.loads(line))
            incoming.put(line)
        def output():
            for _ in range(2):
                incoming.get(timeout=10)
                first.set()
                release.wait(10)
                yield json.dumps({'vectors': [vector], 'device': 'mock', 'tokens': 1}) + '\n'

        process = Mock()
        process.stdin.write.side_effect = write
        process.stdout = output()
        process.poll.return_value = 0
        original_embed = backend.embed
        def embed(texts):
            if texts == ['乙']:
                second.set()
            return original_embed(texts)

        used = set()
        def model(messages, **kwargs):
            label = user_question(messages)
            if label == '直接答' or label in used:
                return response('完成')
            used.add(label)
            return tool_response('search_documents', {'keywords': [label]}, 1)

        with (self.client(library_root=library, document_retriever=retriever) as c,
              patch.object(agent, 'chat', side_effect=model),
              patch.object(backend, 'embed', side_effect=embed),
              patch('src.xinjue.models.local_embeddings.subprocess.Popen', return_value=process) as launch):
            a = c.post('/api/sessions').json()['id']
            b = c.post('/api/sessions').json()['id']
            ja = self.submit(c, a, '甲')
            try:
                self.assertTrue(first.wait(5))
                self.wait(c, self.submit(c, b, '直接答'))
                jb = self.submit(c, b, '乙')
                self.assertTrue(second.wait(5))
                self.assertEqual(writes, [['甲']])
            finally:
                release.set()
            self.wait(c, ja)
            self.wait(c, jb)
            self.assertEqual(writes, [['甲'], ['乙']])
            self.assertEqual(backend.calls, 2)
            launch.assert_called_once()

    @unittest.skipUnless(os.name == 'nt', 'Windows 文件共享语义')
    def test_reader_does_not_fail_a_turn_or_repeat_the_model_call(self):
        from src.xinjue.storage import session_memory

        service = AgentService(data_root=self.data)
        self.addCleanup(service.close)
        session = service.open_session()
        path = session.directory / 'state.json'
        blocked = Event()
        real_replace = os.replace
        handle = None
        def hold_state(messages, **kwargs):
            nonlocal handle
            handle = path.open('rb')
            return response('只回答一次')
        def replace(src, dst):
            try:
                real_replace(src, dst)
            except PermissionError:
                if Path(dst) == path:
                    blocked.set()
                raise
        results = []
        with patch.object(agent, 'chat', side_effect=hold_state) as model, patch.object(session_memory.os, 'replace', replace):
            worker = Thread(target=lambda: results.append(service.send_message('测试')))
            worker.start()
            try:
                self.assertTrue(blocked.wait(5))
            finally:
                if handle:
                    handle.close()
                worker.join(5)
            self.assertEqual(results[0].status, 'completed')
            self.assertEqual(service.conversation_history(session)[-1]['text'], '只回答一次')
            model.assert_called_once()

    def test_reopen_marks_running_and_queued_without_replay(self):
        from src.xinjue.storage import conversation

        service = AgentService(data_root=self.data)
        self.addCleanup(service.close)
        session = service.open_session()
        a, b = 'a' * 32, 'b' * 32
        service.enqueue_question(a, '第一问')
        service.enqueue_question(b, '第二问')
        conversation.begin_turn(session, a, '第一问', {})
        service.close()  # Simulate losing the owner after accepting both questions.
        with patch.object(agent, 'chat') as model:
            with self.client() as c:
                view = c.get('/api/sessions/'+session.session_id).json()
                self.assertEqual([m['status'] for m in view['messages']], ['unconfirmed'] * 2)
            for _ in range(2):
                session = service.open_session(session.session_id)
                rows = service.conversation_history(session)
                self.assertEqual([m['turn_id'] for m in rows], [a, a, b, b])
                self.assertEqual([m['status'] for m in rows[1::2]], ['interrupted', 'interrupted'])
                self.assertIn('未开始', rows[-1]['text'])
                service.close()
            model.assert_not_called()

    def test_connected_cli_joins_the_web_queue_over_loopback(self):
        import uvicorn
        from src.xinjue.interfaces.cli import main
        from src.xinjue.interfaces.connected_cli import LocalClient
        from src.xinjue.interfaces.web import create_app
        first, release, received = Event(), Event(), Event()

        def model(messages, **kwargs):
            if user_question(messages) == '网页提问':
                first.set()
                release.wait(10)
                return response('网页答复')
            return response('终端答复')

        with socket.socket() as sock, patch.object(agent, 'chat', side_effect=model):
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(create_app(AgentService(data_root=self.data)), log_level='error'))
            thread = Thread(target=server.run, kwargs={'sockets': [sock]})
            thread.start()
            try:
                deadline = monotonic() + 6
                while not server.started and monotonic() < deadline:
                    sleep(.02)
                self.assertTrue(server.started)
                client = LocalClient(port)
                sid = client.request('sessions', {})['id']
                url = 'sessions/' + sid
                client.request(url+'/messages', {'mode': 'work', 'text': '网页提问'})
                self.assertTrue(first.wait(5))
                output = io.StringIO()
                def terminal():
                    with redirect_stdout(output):
                        main(['connect', '--port', str(port), '--session', sid, '--ask', '终端提问'])
                        received.set()
                cli = Thread(target=terminal)
                cli.start()
                try:
                    deadline = monotonic() + 5
                    while len(client.request(url)['jobs']) < 2 and monotonic() < deadline:
                        sleep(.02)
                    self.assertEqual(client.request(url)['jobs'][1]['status'], 'queued')
                finally:
                    release.set()
                    cli.join(10)
                self.assertTrue(received.is_set(), output.getvalue())
                self.assertIn('Xinjue：终端答复', output.getvalue())
                self.assertEqual([row['text'] for row in client.request(url)['messages']],
                                 ['网页提问', '网页答复', '终端提问', '终端答复'])
            finally:
                release.set()
                server.should_exit = True
                thread.join(10)
            self.assertFalse(thread.is_alive())
