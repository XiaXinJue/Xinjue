"""调查轨迹、自动规模和单文件检索的行为回归。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock
from src.xinjue.tools.registry import execute_tool, create_registry
from src.xinjue.knowledge.documents import snapshot

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.core.investigation import Investigation
from src.xinjue.knowledge.documents import search_documents
from src.xinjue.knowledge.reading import list_with_scale, encoded_bytes
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response


class InvestigationTests(unittest.TestCase):
    def test_audit_survives_scope_and_calculation_failures(self):
        state = Investigation()
        state.start_document_contract('营业收入增长的主要原因是什么？')
        source = dict(path='report.md', sha256='v', start_line=1, end_line=1)
        state.observe('read_document', {}, dict(ok=True, content='收入 110 元', **source))
        state.update([dict(item_id='E1', question='營業收入', status='supported',
                           finding='收入110元', sources=[source])])
        self.assertNotIn(state.required[0], state.required_gaps())
        state.observe('calculate', dict(operation='divide', a=110, b=100), dict(ok=True, result=1.1))
        answer = state.partial_answer(exclude_scope=True)
        for value in ('收入110元', 'report.md', '110 ÷ 100 = 1.1', '结论未通过'):
            self.assertIn(value, answer)
        state.observe('calculate', dict(operation='divide', a=110, b=0), dict(ok=False))
        answer = state.partial_answer()
        for value in ('待复核算式：110 ÷ 0', '收入 110 元', '仍待确认'):
            self.assertIn(value, answer)

    def test_required_fields_survive_replacement_and_record_checked_unknown(self):
        state = Investigation()
        state.start_document_contract('营业收入同比变化多少？')
        first, second = state.required
        unknown = dict(question=second, status='unknown', sources=[], finding='检索未找到比较基准')
        with self.assertRaises(ValueError):
            state.update([unknown])
        state.observe('search_documents', {'keywords':['同比']}, {'ok':True, 'matches':[]})
        state.update([unknown])
        self.assertEqual(state.required_gaps(), [first])
        self.assertIn('已查仍未知', state.partial_answer())
        self.assertIn('待核实', state.partial_answer())

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root/'library'
        self.library.mkdir()
        (self.library/'a.md').write_text('# 标题\n延展需要书面确认。\n试用是例外。\n', encoding='utf-8')
        (self.library/'b.txt').write_text('无关资料\n', encoding='utf-8')

    def test_index_check_count_does_not_certify_exclusion(self):
        state = Investigation()
        claim = '退款依据见 R04 第2行。其他文件均不涉及退款。'
        self.assertEqual(state.limit_search_claims(claim), claim)
        state.observe('search_documents', {}, {'ok': True, 'index_files_checked': 10, 'files_read': 10})
        self.assertEqual(state.reads, [])
        self.assertEqual(state.searches[-1]['index_files_checked'], 10)
        self.assertNotIn('files_read', state.searches[-1])
        result = state.limit_search_claims(claim)
        self.assertIn('退款依据见 R04 第2行。', result)
        self.assertNotIn('其他文件均不涉及', result)
        scoped = '在已读片段中，未发现其他规定。'
        self.assertEqual(state.limit_search_claims(scoped), scoped)

    def test_full_read_claims_follow_delivered_pages(self):
        state = Investigation()
        root = self.root / 'numbered'
        root.mkdir()
        for n in range(1, 25):
            (root / f'D{n:02}.txt').write_text('主条款\n附则', encoding='utf-8')
        for offset in (0, 10, 20):
            state.observe('list_files', {'offset': offset}, list_with_scale(root, offset=offset))
        registry = create_registry(root, self.root / 'outputs')

        def read(n, **options):
            args = {'path': f'D{n:02}.txt', **options}
            result = execute_tool('read_file', json.dumps(args), registry=registry)
            state.observe('read_file', args, result)

        for n in range(1, 25):
            if not 6 <= n <= 10:
                read(n)
        claim = '我把 24 份资料都读完了，其中有两条门禁规定。'
        corrected = '本轮回读记录可确认已完整阅读 19 份资料，其中有两条门禁规定。'
        self.assertEqual(state.limit_search_claims(claim), corrected)
        state.observe('search_documents', {}, {'ok': True, 'index_files_checked': 24})
        read(6, max_lines=1)
        self.assertEqual(state.limit_search_claims(claim), corrected)
        self.assertEqual(state.limit_search_claims('> ' + claim), '> ' + claim)
        read(6, start_line=2)
        for n in range(7, 11):
            read(n)
        for answer in (claim, '资料库里共 24 条，我已全部读过。', '我已读完全部24份资料。'):
            self.assertEqual(state.limit_search_claims(answer), answer)
        wrong_number = '我已读完全部25份资料。'
        self.assertNotEqual(state.limit_search_claims(wrong_number), wrong_number)
        state.directory_pages.pop(1)
        self.assertNotEqual(state.limit_search_claims(claim), claim)

    def test_single_file_search_and_directory_are_consistent(self):
        one = search_documents(self.library, ['延展'], path='a.md')
        all_files = search_documents(self.library, ['延展'])
        self.assertEqual(one['matches'], all_files['matches'])
        self.assertTrue(one['scan_complete'])
        for path in ('../escape.md', 'missing.md'):
            with self.assertRaises(ValueError):
                search_documents(self.library, ['延展'], path=path)

    def test_automatic_scale_is_paged_and_preserves_errors(self):
        (self.library/'bad.txt').write_bytes(b'\xff')
        page = list_with_scale(self.library, limit=1)
        self.assertEqual(page['entries'][0]['scale']['strategy'], 'full_read')
        self.assertTrue(page['has_more'])
        self.assertEqual(page['next_offset'], 1)
        names = []
        while True:
            self.assertLessEqual(encoded_bytes(page), 6000)
            names.extend(e['path'] for e in page['entries'])
            if not page['has_more']:
                break
            page = list_with_scale(self.library, offset=page['next_offset'], limit=1)
        self.assertEqual(names, ['a.md', 'b.txt', 'bad.txt'])
        self.assertIn('scale_error', page['entries'][0])

    def test_search_is_not_read_evidence_and_versions_do_not_merge(self):
        state = Investigation()
        source = {'path': 'a.md', 'sha256': 'a'*64, 'start_line': 1, 'end_line': 3}
        state.observe('search_documents', {'keywords': ['延展']}, {'ok': True, 'matches': [source]})
        with self.assertRaises(ValueError):
            state.update([{'question': '是否延展', 'status': 'supported', 'sources': [source]}])
        for start, end in ((1, 1), (2, 3)):
            state.observe('read_file', {}, dict(source, ok=True, start_line=start, end_line=end, content='原文'))
        self.assertTrue(state.covers(source))
        self.assertTrue(state.update([{'question': '是否延展', 'status': 'supported', 'sources': [source]}])['ok'])
        self.assertFalse(state.covers(dict(source, sha256='b'*64)))
        with self.assertRaises(ValueError):
            state.update([{'question': '是否延展', 'status': 'supported', 'sources': []}])

    def test_context_is_bounded_and_does_not_change_saved_messages(self):
        state = Investigation()
        messages = [{'role': 'user', 'content': '查资料'}]
        self.assertEqual(state.inject(messages, [], 20), messages)
        injected = state.inject(messages, [], 10000)
        self.assertEqual(len(messages), 1)
        self.assertEqual(injected[-1], messages[-1])
        self.assertIn('程序调查进度', injected[0]['content'])

    def test_trimmed_delivery_is_recorded_and_restored_from_state(self):
        service = AgentService(data_root=self.root/'data', library_root=self.library, review_reports=False)
        self.addCleanup(service.close)
        sid = service.open_session().session_id
        step = 0
        def chat(messages, tools, max_output_tokens):
            nonlocal step
            step += 1
            if step == 1:
                return tool_response('enable_tools', {'names': ['update_investigation']}, step)
            if step == 2:
                return tool_response('read_file', {'path': 'a.md', 'max_lines': 2}, step)
            if step == 3:
                read = json.loads(messages[-1]['content'])
                source = {k: read[k] for k in ('path','sha256','start_line','end_line')}
                return tool_response('update_investigation', {'items': [
                    {'question': '延展条件', 'status': 'supported', 'sources': [source]},
                    {'question': '例外', 'status': 'pending', 'sources': []}]}, step)
            return response('已读部分，例外待查')
        with patch.object(agent, 'chat', side_effect=chat):
            self.assertEqual(service.send_message('调查').status, 'completed')
        evidence = service.session.state['investigation']['data']
        self.assertEqual(evidence['reads'][0]['end_line'], 2)
        self.assertEqual(evidence['items'][1]['status'], 'pending')
        service.close()
        service.open_session(sid)
        self.assertEqual(service.session.state['investigation']['data'], evidence)
        self.assertFalse(any('程序调查进度' in m.get('content', '') for m in service.session.messages))

    def test_record_limits_are_explicit(self):
        state = Investigation()
        for i in range(24):
            state.observe('search_documents', {'keywords': [str(i)]}, {'ok': True, 'matches': []})
        self.assertEqual(len(state.searches), 20)
        self.assertTrue(state.snapshot()['records_omitted'])

    def test_runtime_review_evidence_is_program_supplied_and_not_model_self_assessment(self):
        state = Investigation()
        state.items = [{'question':'模型猜测', 'status':'supported'}]
        page = list_with_scale(self.library, limit=1)
        state.observe('list_files', {'limit':1}, page)
        context = state.review_context()
        self.assertNotIn('items', context)
        self.assertTrue(context['directory_pages'][0]['has_more'])
        state.observe('search_documents', {'keywords':['延展']}, {'ok':True, 'matches':[], 'scan_complete':True,
                                                                'has_more':False, 'files_read':2, 'error_count':0})
        self.assertTrue(state.review_context()['searches'][0]['scan_complete'])
        self.assertEqual(state.review_context()['searches'][0]['files_read'], 2)
        registry = create_registry(self.library, self.root/'outputs')
        forged = execute_tool('save_report', json.dumps({'runtime_context':{'reads':['伪造']}}), registry=registry)
        self.assertFalse(forged['ok'])

    def test_service_passes_actual_prior_directory_and_reads_to_reviewer(self):
        service = AgentService(data_root=self.root/'data', library_root=self.library)
        self.addCleanup(service.close)
        service.open_session()
        source = {'path':'a.md','start_line':1,'end_line':3,'sha256':snapshot(self.library,'a.md')[1]}
        replies = [tool_response('list_files', {}, 1), tool_response('read_document', {'path':'a.md'}, 2),
                   tool_response('save_report', {'filename':'r.md','content':'需书面确认','sources':[source]}, 3), response('结束')]
        reviewer = Mock(return_value={'approved':True, 'suggestions':[]})
        with patch.object(agent, 'chat', side_effect=replies), patch('src.xinjue.application.service.ReportReviewer', return_value=reviewer):
            self.assertEqual(service.send_message('核查并保存').status, 'completed')
        evidence = reviewer.call_args.args[1]
        context = json.loads(next(e['excerpt'] for e in evidence if e['path']=='@runtime'))
        self.assertEqual(context['reads'], [source])
        self.assertEqual(len(context['directory_pages'][0]['entries']), 2)
