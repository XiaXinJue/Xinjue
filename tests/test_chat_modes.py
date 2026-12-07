"""Offline coverage of mode selection, context isolation and interrupted streams."""
import asyncio
import json
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, current_thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from importlib.util import find_spec

from src.xinjue.application.chat import ChatStream, chat_messages
from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.core.context_policy import ContextPolicy
from tests.test_session_memory import response


class ChatContextTests(unittest.TestCase):
    def test_budget_preserves_recent_exchanges_and_excludes_later_questions(self):
        rows = [
            {'role': 'user', 'text': 'x' * 2000}, {'role': 'assistant', 'text': 'old answer'},
            {'role': 'user', 'text': 'recent'}, {'role': 'assistant', 'text': 'recent answer'},
            {'role': 'user', 'turn_id': 'current', 'text': 'question'},
            {'role': 'user', 'turn_id': 'later', 'text': 'future'},
        ]
        policy = ContextPolicy(input_limit_bytes=550, headroom_bytes=1)
        messages = chat_messages(rows, 'current', policy)
        self.assertEqual([m['content'] for m in messages[1:]], ['recent', 'recent answer', 'question'])
        rows[4]['text'] *= 1000
        with self.assertRaisesRegex(ValueError, '超出'):
            chat_messages(rows, 'current', policy)

    def test_sdk_decodes_sse_without_tool_definitions(self):
        from src.xinjue.models import openai_chat
        from src.xinjue.models.profile import ModelProfile, model_scope

        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for delta, reason in [('第一', None), ('段', 'stop')]:
                    packet = {'id': 'test', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                              'choices': [{'index': 0, 'delta': {'content': delta}, 'finish_reason': reason}]}
                    self.wfile.write(('data: ' + json.dumps(packet) + '\n\n').encode())
                self.wfile.write(b'data: [DONE]\n\n')

            def log_message(self, *args):
                pass

        chunks = []
        with ThreadingHTTPServer(('127.0.0.1', 0), Endpoint) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                local = {'api_key': 'offline', 'base_url': f'http://127.0.0.1:{server.server_port}/v1',
                         'max_retries': 0, 'timeout': 4}
                with patch.object(openai_chat, '_client_options', return_value=local), model_scope(ModelProfile()):
                    stream = ChatStream(on_text=chunks.append)
                    result = asyncio.run(stream.receive([{'role': 'user', 'content': 'hello'}], 42))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual((chunks, stream.text, result), (['第一', '段'], '第一段', 'completed'))
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0]['stream'])
        self.assertEqual(requests[0]['max_tokens'], 42)
        self.assertNotIn('tools', requests[0])

    def test_cli_switches_modes_and_prints_stream_once(self):
        from src.xinjue.interfaces.cli import main

        async def chat(messages, *, max_output_tokens):
            yield '片', None
            yield '段', 'stop'

        output = StringIO()
        with (TemporaryDirectory() as temp, patch('builtins.input', side_effect=['你好', '/work', '整理', '/exit']),
              patch('src.xinjue.application.chat.stream_chat', chat), redirect_stdout(output),
              patch.object(agent, 'chat', return_value=response('工作答复'))):
            main(['--data-root', temp])
        self.assertEqual(output.getvalue().count('Xinjue：片段'), 1)
        self.assertIn('Xinjue：工作答复', output.getvalue())

    def test_stop_when_loop_handles_cancel_before_dispatch_returns(self):
        ready, settling = Event(), Event()
        stream = ChatStream()
        results = []
        loop = asyncio.new_event_loop()
        lock = Lock()

        class ObservedLock:
            def __enter__(self):
                if ready.is_set() and current_thread() is receiver:
                    settling.set()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

        async def model(messages, *, max_output_tokens):
            yield '片段', None
            ready.set()
            await asyncio.sleep(5)

        def receive():
            results.append(loop.run_until_complete(stream.receive([], 20)))

        receiver = Thread(target=receive)
        original = loop.call_soon_threadsafe
        def dispatch(cancel):
            original(cancel)
            self.assertTrue(settling.wait(3))

        with (patch.object(stream, '_lock', ObservedLock()), patch.object(loop, 'call_soon_threadsafe', dispatch),
              patch('src.xinjue.application.chat.stream_chat', model)):
            receiver.start()
            try:
                self.assertTrue(ready.wait(3))
                self.assertTrue(stream.stop())
            finally:
                receiver.join(6)
                loop.close()
        self.assertEqual(results, ['stopped'])
        self.assertEqual(stream.text, '片段')

    def test_stream_distinguishes_output_limit_and_disconnect(self):
        for finish in ('length', None):
            async def model(messages, *, max_output_tokens):
                yield 'partial', finish
            stream = ChatStream()
            with patch('src.xinjue.application.chat.stream_chat', model):
                if finish is None:
                    with self.assertRaisesRegex(ValueError, '未返回完整回答'):
                        asyncio.run(stream.receive([], 20))
                else:
                    self.assertEqual(asyncio.run(stream.receive([], 20)), 'truncated')
                self.assertEqual(stream.text, 'partial')
                self.assertFalse(stream.stop())


@unittest.skipUnless(find_spec('fastapi') and find_spec('httpx'), '需要网页依赖')
class ChatModeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'

    def client(self):
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app

        return TestClient(create_app(AgentService(data_root=self.data)),
                          base_url='http://localhost', headers={'X-Xinjue-Action': 'local'})

    def submit(self, client, url, text, mode=None):
        payload = {'text': text}
        if mode:
            payload['mode'] = mode
        result = client.post(url + '/messages', json=payload)
        self.assertEqual(result.status_code, 202, result.text)
        return '/api/jobs/' + result.json()['id']

    def finished(self, client, job, status='completed'):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            state = client.get(job).json()
            if state['done']:
                self.assertEqual(state['status'], status, state)
                return
            sleep(.02)
        self.fail('任务未及时结束')

    def test_switch_after_work_and_skip_bound_document_and_other_sessions(self):
        prompts = []
        async def chat(messages, *, max_output_tokens):
            prompts.append(messages)
            yield '简短答复', 'stop'

        doc = self.root / '本机合同.txt'
        doc.write_text('原文私有内容', encoding='utf-8')
        with self.client() as client, patch('src.xinjue.application.chat.stream_chat', chat):
            def new():
                return '/api/sessions/' + client.post('/api/sessions').json()['id']
            other, url = new(), new()
            self.assertEqual(client.get(url).json()['mode'], 'chat')
            self.finished(client, self.submit(client, other, '其他会话内容'))
            with patch.object(agent, 'chat', return_value=response('可见的工作结果')):
                self.finished(client, self.submit(client, url, '整理这些规定', 'work'))
            self.assertEqual(client.post(url + '/document', json={'path': str(doc)}).status_code, 200)
            with (patch('src.xinjue.application.service.search_memory') as memory,
                  patch('src.xinjue.application.service.run_turn') as work,
                  patch.object(AgentService, 'send_document') as document):
                self.finished(client, self.submit(client, url, '改写上一条', 'chat'))
                memory.assert_not_called()
                work.assert_not_called()
                document.assert_not_called()
            self.assertEqual(prompts[-1][1:], [
                {'role': 'user', 'content': '整理这些规定'},
                {'role': 'assistant', 'content': '可见的工作结果'},
                {'role': 'user', 'content': '改写上一条'}])
            view = client.get(url).json()
            self.assertEqual(view['document'], str(doc))
            user, answer = view['messages'][-2:]
            self.assertNotIn('document', user)
            self.assertEqual((user['source_paths'], answer['reads'], answer['reports']), ({}, [], []))
            self.assertEqual(answer['mode'], 'chat')
            self.assertEqual(client.post(url + '/messages', json={'text':'x', 'mode':'unknown'}).status_code, 422)
        with self.client() as reopened:
            self.assertEqual(reopened.get(url).json()['mode'], 'chat')
            self.assertEqual(reopened.get(url).json()['messages'], view['messages'])

    def test_stop_preserves_partial_then_queued_work_inherits_visible_exchange(self):
        streaming, closed = Event(), Event()
        work_input = []
        async def model(messages, *, max_output_tokens):
            try:
                yield '生成的片段', None
                streaming.set()
                await asyncio.wait_for(asyncio.Event().wait(), timeout=8)
            finally:
                closed.set()

        def work(messages, **kwargs):
            work_input.extend(messages)
            return response('工作完成')

        with (self.client() as client, patch('src.xinjue.application.chat.stream_chat', model),
              patch.object(agent, 'chat', side_effect=work)):
            url = '/api/sessions/' + client.post('/api/sessions').json()['id']
            first = self.submit(client, url, '写两句')
            self.assertTrue(streaming.wait(4))
            second = self.submit(client, url, '继续工作', 'work')
            pending = client.get(url).json()['jobs']
            self.assertEqual([j['mode'] for j in pending], ['chat', 'work'])
            self.assertEqual(pending[0]['partial'], '生成的片段')
            self.assertEqual(pending[1]['status'], 'queued')
            self.assertEqual(client.post(second + '/stop', json={}).status_code, 409)
            self.assertEqual(client.post(first + '/stop', json={}).status_code, 200)
            self.finished(client, first, 'stopped')
            self.assertTrue(closed.is_set())
            self.finished(client, second)
            self.assertEqual(client.post(first + '/stop', json={}).json()['status'], 'stopped')
            rows = client.get(url).json()['messages']
            self.assertEqual([(r['text'], r['mode']) for r in rows], [
                ('写两句','chat'), ('生成的片段','chat'), ('继续工作','work'), ('工作完成','work')])
            self.assertEqual(rows[1]['status'], 'stopped')
            self.assertIn({'role': 'assistant', 'content':'生成的片段'}, work_input)
            self.assertEqual(client.post('/api/jobs/unknown/stop', json={}).status_code, 404)

    def test_legacy_session_defaults_to_work(self):
        service = AgentService(data_root=self.data)
        session = service.open_session()
        state_path = session.directory / 'state.json'
        service.close()
        state = json.loads(state_path.read_text(encoding='utf-8'))
        del state['initial_mode']
        state_path.write_text(json.dumps(state), encoding='utf-8')
        with self.client() as client, patch.object(agent, 'chat', return_value=response('原模式答复')):
            url = '/api/sessions/' + session.session_id
            self.assertEqual(client.get(url).json()['mode'], 'work')
            self.finished(client, self.submit(client, url, '继续'))
            self.assertEqual(client.get(url).json()['messages'][-1]['mode'], 'work')
