"""云端文档流程的离线契约测试；绝不创建真实网络客户端。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from src.xinjue.application.document_service import ask_document
from src.xinjue.application.service import AgentService
from src.xinjue.models.profile import ModelProfile
from src.xinjue.models.deepseek_files import DeepSeekFiles


class CloudDocumentTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.file = self.root/'report.pdf'
        self.file.write_bytes(b'%PDF-test fixture')
        self.backend = Mock(scope='account-test')
        self.backend.upload.return_value = {'id': 'file-api-test'}
        self.backend.answer.return_value = {'answer': '结论；第三章附近，页码未确认。',
                                          'usage': {'prompt_tokens': 1234}, 'model': 'fake'}

    def ask(self, **kwargs):
        return ask_document(self.root, self.backend, self.file, '说明条件', **kwargs)

    def test_reuse_mode_and_changed_file(self):
        first = self.ask()
        self.assertEqual(self.backend.answer.call_args.args[3], 4096)
        self.ask(max_output_tokens=512)
        self.assertEqual(self.backend.answer.call_args.args[3], 512)
        self.assertEqual(self.backend.upload.call_count, 1)
        self.assertEqual(self.backend.retrieve.call_count, 1)
        self.assertIsNone(first['budget']['cloud_document_tokens'])
        self.assertFalse(first['budget']['preflight_complete'])
        self.ask(mode='rich')
        self.assertEqual(self.backend.upload.call_args.args[1], 'rich_layout_recognition')
        self.file.write_bytes(b'%PDF-changed')
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 3)

    def test_unknown_upload_is_not_repeated(self):
        self.backend.upload.side_effect = TimeoutError('unknown result')
        with self.assertRaises(TimeoutError):
            self.ask()
        with self.assertRaisesRegex(ValueError, '未确认'):
            self.ask()
        self.assertEqual(self.backend.upload.call_count, 1)
        self.backend.answer.assert_not_called()

    def test_answer_failure_reuses_successful_upload(self):
        self.backend.answer.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.ask()
        self.backend.answer.side_effect = None
        self.backend.answer.return_value = {'answer': 'ok', 'usage': None}
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 1)

    def test_changed_account_and_expiration_do_not_reuse(self):
        self.backend.upload.return_value = {'id': 'file-api-test', 'expires_at': 1}
        self.ask()
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 2)
        self.backend.scope = 'different-account'
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 3)

    def test_invalid_input_does_not_upload(self):
        with self.assertRaises(ValueError):
            self.ask(mode='invalid')
        with self.assertRaises(ValueError):
            ask_document(self.root, self.backend, self.file, ' ')
        self.backend.upload.assert_not_called()

    def test_text_purpose_and_file_mutation(self):
        self.file = self.root/'notes.md'
        self.file.write_text('hello', encoding='utf-8')
        self.ask()
        self.assertEqual(self.backend.upload.call_args.args[1], 'user_data')
        self.file.write_text('new', encoding='utf-8')
        def mutate(stream, purpose):
            self.file.write_text('mutated', encoding='utf-8')
            return {'id': 'file-api-changed'}
        self.backend.upload.side_effect = mutate
        with self.assertRaisesRegex(ValueError, '发生变化'):
            self.ask()

    def test_service_preserves_question_answer_and_usage(self):
        service = AgentService(data_root=self.root/'sessions-data')
        self.addCleanup(service.close)
        session = service.open_session()
        result = service.send_document(self.file, '说明条件', backend=self.backend)
        self.assertEqual(result.status, 'completed', result)
        self.assertIn('report.pdf', result.answer)
        self.assertIn('说明条件', session.messages[-2]['content'])
        question, answer = service.conversation_history(session)
        self.assertEqual(question['document']['path'], str(self.file))
        self.assertEqual([question['text'], answer['text']], ['说明条件', result.answer])
        self.assertEqual(answer['turn_id'], result.run_id)
        events = [json.loads(line) for line in result.trace_path.read_text(encoding='utf-8').splitlines()]
        event = next(e for e in events if e['event'] == 'document_answer')
        self.assertEqual(event['data']['usage']['prompt_tokens'], 1234)

    def test_adapter_contract_and_truncation(self):
        with patch.dict('os.environ', {'DEEPSEEK_API_KEY': 'test-only'}), patch('src.xinjue.models.deepseek_files.OpenAI') as sdk:
            backend = DeepSeekFiles(ModelProfile())
            self.assertEqual(sdk.call_args.kwargs['max_retries'], 0)
            self.assertEqual(sdk.call_args.kwargs['timeout'], 300.0)
            response = Mock(model='fake', usage=None)
            response.choices = [Mock(finish_reason='stop', message=Mock(tool_calls=None, content='answer'))]
            sdk.return_value.chat.completions.create.return_value = response
            backend.answer('file-api-x', 'question', 'report.pdf', 200)
            request = sdk.return_value.chat.completions.create.call_args.kwargs
            self.assertEqual(request['messages'][1]['content'][0], {'type': 'file', 'file_id': 'file-api-x'})
            self.assertNotIn('tools', request)
            response.choices[0].finish_reason = 'length'
            partial = backend.answer('file-api-x', 'question', 'report.pdf', 200)
            self.assertEqual((partial['answer'], partial['finish_reason']), ('answer', 'length'))
            response.choices[0].message.content = ''
            with self.assertRaises(ValueError):
                backend.answer('file-api-x', 'question', 'report.pdf', 200)

    def test_followups_reset_and_restart(self):
        self.ask()
        self.ask()
        history = self.backend.answer.call_args.kwargs['history']
        self.assertEqual([m['role'] for m in history], ['user', 'assistant'])
        self.ask(new_conversation=True)
        self.assertEqual(self.backend.answer.call_args.kwargs['history'], [])
        self.assertEqual(self.backend.upload.call_count, 1)
        self.ask()
        self.assertEqual(len(self.backend.answer.call_args.kwargs['history']), 2)

    def test_retry_requires_explicit_flag(self):
        self.backend.upload.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.ask()
        self.backend.upload.side_effect = None
        with self.assertRaises(ValueError):
            self.ask()
        self.ask(retry_upload=True)
        self.assertEqual(self.backend.upload.call_count, 2)

    def test_long_history_stops_before_model_call(self):
        self.backend.answer.return_value = {'answer': 'a'*60001, 'usage': None}
        self.ask()
        calls = self.backend.answer.call_count
        with self.assertRaisesRegex(ValueError, 'document-new'):
            self.ask()
        self.assertEqual(self.backend.answer.call_count, calls)
        self.ask(new_conversation=True)

    def test_usage_event_reaches_cli(self):
        from src.xinjue.interfaces.context_status import ContextStatus
        details = Mock()
        status = ContextStatus(details)
        event = {'event': 'document_usage', 'data': {'usage': None, 'budget': {'prior_turns': 0}}}
        status(event)
        details.assert_called_once_with(event)

    def test_real_sdk_request_serialization_without_network(self):
        import httpx2 as httpx
        from openai import OpenAI
        requests = []
        def handle(request):
            requests.append(request)
            if request.url.path == '/files':
                body = request.read()
                self.assertIn(b'name="expires_after[anchor]"', body)
                self.assertIn(b'name="expires_after[seconds]"', body)
                self.assertLess(body.index(b'name="purpose"'), body.index(b'name="file"'))
                return httpx.Response(200, json={'id': 'file-api-wire', 'object': 'file',
                    'bytes': 17, 'created_at': 1, 'filename': 'report.pdf', 'purpose': 'text_recognition'})
            payload = json.loads(request.read())
            self.assertEqual(payload['messages'][1]['content'], 'earlier question')
            refs = [b for m in payload['messages'] if isinstance(m['content'], list)
                    for b in m['content'] if b['type'] == 'file']
            self.assertEqual(refs, [{'type': 'file', 'file_id': 'file-api-wire'}])
            return httpx.Response(200, json={'id': 'chatcmpl-test', 'object': 'chat.completion',
                'created': 1, 'model': 'deepseek-flash', 'choices': [{'index': 0,
                'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'answer'}}],
                'usage': {'prompt_tokens': 1000, 'completion_tokens': 20, 'total_tokens': 1020}})
        backend = DeepSeekFiles.__new__(DeepSeekFiles)
        backend.client = OpenAI(api_key='test-only', base_url='https://test.invalid', max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(handle)))
        self.addCleanup(backend.client.close)
        with self.file.open('rb') as stream:
            upload = backend.upload(stream, 'text_recognition')
        result = backend.answer(upload['id'], 'next question', 'report.pdf', 100,
            history=[{'role': 'user', 'content': 'earlier question'}, {'role': 'assistant', 'content': 'earlier answer'}])
        self.assertEqual(result['usage']['prompt_tokens'], 1000)
        self.assertEqual(len(requests), 2)

    def test_selection_routes_and_survives_session_reopen(self):
        service = AgentService(data_root=self.root/'active-data')
        self.addCleanup(service.close)
        session = service.open_session()
        ident = session.session_id
        service.select_document(self.file, mode='rich')
        with patch.object(service, 'send_document', return_value='routed') as send:
            self.assertEqual(service.send_message('继续'), 'routed')
            send.assert_called_once_with(str(self.file.resolve()), '继续', mode='rich', run_id=None, continue_from=None)
        service.close()
        service.open_session(ident)
        self.assertEqual(service.current_document()['mode'], 'rich')
        service.select_document()
        self.assertEqual(service.current_document(), {})
        service.open_session()
        self.assertEqual(service.current_document(), {})

    def test_document_switch_and_list(self):
        service = AgentService(data_root=self.root/'switch-data')
        self.addCleanup(service.close)
        service.open_session()
        self.assertEqual(service.send_document(self.file, '一', backend=self.backend).status, 'completed')
        other = self.root/'other.pdf'
        other.write_bytes(b'%PDF-other')
        self.assertEqual(service.send_document(other, '二', backend=self.backend).status, 'completed')
        self.assertEqual(self.backend.answer.call_args.kwargs['history'], [])
        self.assertEqual(service.current_document()['path'], str(other.resolve()))
        self.assertEqual(len(service.documents()), 2)
        service.send_document(self.file, '继续一', backend=self.backend)
        self.assertEqual(len(self.backend.answer.call_args.kwargs['history']), 2)

    def test_file_size_rejected_without_upload(self):
        big = self.root/'big.txt'
        with big.open('wb') as f:
            f.truncate(32*1024*1024+1)
        with self.assertRaisesRegex(ValueError, '大小限制'):
            ask_document(self.root, self.backend, big, '问题')
        self.backend.upload.assert_not_called()

    def test_cloud_404_reuploads_and_keeps_history(self):
        import httpx2 as httpx
        from openai import NotFoundError
        self.ask()
        self.backend.retrieve.side_effect = NotFoundError('missing', response=httpx.Response(404,
            request=httpx.Request('GET', 'https://test.invalid/files/x')), body={})
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 2)
        self.assertEqual(len(self.backend.answer.call_args.kwargs['history']), 2)

    def test_output_limit_then_local_explanation_and_explicit_retry(self):
        from src.xinjue.models.deepseek_files import IncompleteDocumentResponse
        service = AgentService(data_root=self.root/'limit-data')
        self.addCleanup(service.close)
        sid = service.open_session().session_id
        service.select_document(self.file)
        self.backend.answer.side_effect = IncompleteDocumentResponse('length', {'completion_tokens': 4096})
        failed = service.send_document(self.file, '总结第一章', backend=self.backend)
        self.assertEqual(failed.document_issue, 'output_limit')
        self.assertIn('4,096 token', failed.answer)
        self.assertEqual(self.backend.answer.call_args.args[3], 4096)
        self.assertEqual(service.conversation_history(service.session)[-1]['document_issue'], 'output_limit')

        service.close()
        service.open_session(sid)
        with patch('src.xinjue.models.deepseek_files.DeepSeekFiles') as cloud:
            follow = service.send_message('什么意思？')
            cloud.assert_not_called()
        self.assertEqual(follow.status, 'completed')
        self.assertIn('输出上限', follow.answer)
        self.backend.answer.side_effect = None
        retry = service.send_document(self.file, '请简要总结第一章', backend=self.backend)
        self.assertEqual(retry.status, 'completed')
        self.assertEqual(self.backend.answer.call_count, 2)
        self.assertEqual(self.backend.upload.call_count, 1)
        self.assertEqual(self.backend.answer.call_args.kwargs['history'], [])
        service.send_document(self.file, '什么意思？', backend=self.backend)
        self.assertEqual(self.backend.answer.call_count, 3)

    def test_context_rejection_stops_without_retry(self):
        import httpx2 as httpx
        from openai import BadRequestError
        service = AgentService(data_root=self.root/'error-data')
        self.addCleanup(service.close)
        service.open_session()
        self.backend.answer.side_effect = BadRequestError('too long', response=httpx.Response(400,
            request=httpx.Request('POST','https://test.invalid/chat/completions')),
            body={'code': 'context_length_exceeded'})
        result = service.send_document(self.file, '问题', backend=self.backend)
        self.assertEqual(result.status, 'error')
        self.assertIn('上下文超限', result.answer)
        self.assertEqual(self.backend.answer.call_count, 1)
        self.assertEqual(service.documents()[0]['status'], 'ready')

    def test_real_observed_missing_file_400_is_normalized(self):
        import httpx2 as httpx
        from openai import BadRequestError
        from src.xinjue.models.deepseek_files import FileUnavailableError
        backend = DeepSeekFiles.__new__(DeepSeekFiles)
        backend.client = Mock()
        response = httpx.Response(400, request=httpx.Request('GET', 'https://test.invalid/files/x'))
        backend.client.files.retrieve.side_effect = BadRequestError('missing', response=response,
            body={'message': 'file_id does not exist or is not created under your account', 'code': 'invalid_request_error'})
        with self.assertRaises(FileUnavailableError):
            backend.retrieve('file-x')
        backend.client.files.retrieve.side_effect = BadRequestError('other', response=response, body={'message': 'other error'})
        with self.assertRaises(BadRequestError):
            backend.retrieve('file-x')
        self.ask()
        self.backend.retrieve.side_effect = FileUnavailableError('missing')
        self.ask()
        self.assertEqual(self.backend.upload.call_count, 2)
