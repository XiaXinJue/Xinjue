import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from src.xinjue.models.embeddings import CloudEmbedder,normalized
from src.xinjue.knowledge.semantic import build_index,SemanticRetriever
from src.xinjue.application.semantic_index import save_index,load_retriever
from src.xinjue.tools.registry import create_registry,execute_tool
from src.xinjue.interfaces.cli import main


class FakeEmbedder:
    identity='test|semantic-v1'
    calls=0
    input_tokens=0
    def embed(self,texts):
        self.calls+=1
        return [normalized([1,0] if '保证款' in t or '押金' in t else [0,1]) for t in texts]


class CloudRetrievalTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.library=self.root/'library';self.library.mkdir()
        (self.library/'a.md').write_text('履约保证款800元。\n验收通过后返还。',encoding='utf-8')
        (self.library/'b.txt').write_text('设备日常维护。',encoding='utf-8')
        self.embedder=FakeEmbedder()

    def backend(self):return SemanticRetriever(build_index(self.library,self.embedder),self.embedder)

    def test_synonym_hit_and_source_positions_are_local(self):
        backend=self.backend()
        result=backend.search(self.library,['押金'],limit=1)
        self.assertEqual(result['matches'][0]['path'],'a.md')
        self.assertIn('1: 履约保证款800元。',result['matches'][0]['content'])
        self.assertFalse(result['scan_complete']);self.assertTrue(result['index_current'])
        self.assertTrue(result['has_more'])
        self.assertEqual(backend.search(self.library,['押金'],offset=1)['matches'][0]['path'],'b.txt')
        self.assertEqual(backend.search(self.library,['押金'],path='b.txt')['matches'][0]['path'],'b.txt')

    def test_hybrid_uses_existing_index_and_versioned_source(self):
        source = self.library/'b.txt'
        source.write_text('第十二条 试验编号AB-120，记录５ mg。', encoding='utf-8')
        (self.library/'a.md').write_text('第十三条 试验编号AB-1200，记录15 mg。', encoding='utf-8')
        self.embedder.identity = 'local-bge-m3|test'
        index = self.root/'index.json'
        save_index(self.library, index, embedder=self.embedder)
        backend = load_retriever(self.library, index, embedder=self.embedder, hybrid=True)
        registry = create_registry(self.library, self.root/'out', retriever=backend)
        def call(tool, **args):
            return execute_tool(tool, json.dumps(args), registry=registry)
        result = call('search_documents', keywords=['第十二条', 'AB-120', '5 mg'])
        self.assertEqual(result['retrieval_method'], 'hybrid_local')
        first, second = result['matches']
        self.assertEqual(first['path'], 'b.txt')
        self.assertEqual(first['missing_identifiers'], [])
        self.assertEqual(set(second['missing_identifiers']), {'第十二条', 'ab-120', '5mg'})
        args = dict(path=first['path'], start_line=first['start_line'], expected_sha256=first['sha256'])
        self.assertTrue(call('read_file', **args)['ok'])
        source.write_text('新版本', encoding='utf-8')
        self.assertFalse(call('read_file', **args)['ok'])

    def test_changed_added_deleted_files_block_before_query_upload(self):
        for action in ('change','add','delete'):
            with self.subTest(action=action):
                backend=self.backend();before=self.embedder.calls
                original=(self.library/'b.txt').read_text(encoding='utf-8')
                if action=='change':(self.library/'b.txt').write_text('改变',encoding='utf-8')
                if action=='add':(self.library/'new.md').write_text('新资料',encoding='utf-8')
                if action=='delete':(self.library/'b.txt').unlink()
                with self.assertRaisesRegex(ValueError,'重建'):backend.search(self.library,['押金'])
                self.assertEqual(self.embedder.calls,before)
                (self.library/'b.txt').write_text(original,encoding='utf-8')
                if (self.library/'new.md').exists():(self.library/'new.md').unlink()

    def test_corrupt_cache_paths_text_vectors_and_model_never_return_fabricated_sources(self):
        index=build_index(self.library,self.embedder)
        for mutate in (lambda d:d['chunks'][0].update(path='../escape.md'),
                       lambda d:d['chunks'][0].update(text='伪造正文'),
                       lambda d:d['chunks'][0].update(vector=[float('nan')]),
                       lambda d:d.update(embedding_identity='other'),lambda d:d.update(root='other')):
            data=copy.deepcopy(index);mutate(data)
            before=self.embedder.calls
            with self.assertRaises(ValueError):SemanticRetriever(data,self.embedder).search(self.library,['押金'])
            self.assertEqual(self.embedder.calls,before)

    def test_index_storage_atomic_failure_preserves_previous_index(self):
        path=self.root/'data/index.json'
        save_index(self.library,path,embedder=self.embedder)
        original=path.read_bytes()
        self.assertEqual(load_retriever(self.library,path,embedder=self.embedder).search(self.library,['押金'])['matches'][0]['path'],'a.md')
        with patch('src.xinjue.storage.session_memory.os.replace',side_effect=OSError('disk')):
            with self.assertRaises(OSError):save_index(self.library,path,embedder=self.embedder)
        self.assertEqual(path.read_bytes(),original)
        with self.assertRaises(ValueError):save_index(self.library,self.library/'index.json',embedder=self.embedder)

    def test_changes_during_upload_do_not_commit_new_index(self):
        path=self.root/'index.json';path.write_text('old',encoding='utf-8')
        embed=self.embedder.embed
        def changing(texts):
            result=embed(texts);(self.library/'a.md').write_text('变动',encoding='utf-8');return result
        self.embedder.embed=changing
        with self.assertRaisesRegex(ValueError,'发生变化'):save_index(self.library,path,embedder=self.embedder)
        self.assertEqual(path.read_text(encoding='utf-8'),'old')

    def test_explicit_cloud_selection_and_registry_do_not_change_default(self):
        backend=self.backend()
        registry=create_registry(self.library,self.root/'out',retriever=backend)
        result=execute_tool('search_documents',json.dumps({'keywords':['押金']}),registry=registry)
        self.assertEqual(result['retrieval_method'],'cloud_embedding')
        self.assertIn('语义',registry['search_documents']['definition']['function']['description'])
        default=create_registry(self.library,self.root/'out')
        self.assertEqual(execute_tool('search_documents',json.dumps({'keywords':['押金']}),registry=default)['matches'],[])
        self.assertFalse(execute_tool('search_documents',json.dumps({'keywords':['押金'],'mode':'all'}),registry=registry)['ok'])
        with patch('src.xinjue.interfaces.cli.save_index',return_value={'files':2}) as build,patch('src.xinjue.interfaces.cli.AgentService') as service:
            main(['--library-root',str(self.library),'--semantic-index',str(self.root/'index.json'),'--build-semantic-index'])
            build.assert_called_once();service.assert_not_called()

    def test_cloud_batch_order_validation_and_error_redaction(self):
        client=Mock();client.embeddings.create.return_value=SimpleNamespace(data=[SimpleNamespace(index=1,embedding=[0,2]),SimpleNamespace(index=0,embedding=[3,0])],usage=SimpleNamespace(prompt_tokens=9))
        embedder=CloudEmbedder(base_url='https://embedding.example/v1',model='test',api_key='secret',client=client)
        self.assertEqual(embedder.embed(['a','b']),[[1,0],[0,1]])
        self.assertEqual(embedder.input_tokens,9)
        client.embeddings.create.side_effect=RuntimeError('secret and document body')
        with self.assertRaises(ValueError) as error:embedder.embed(['a'])
        self.assertNotIn('secret',str(error.exception))
        client.embeddings.create.side_effect=None
        client.embeddings.create.return_value.data=[SimpleNamespace(index=1,embedding=[1,0])]
        with self.assertRaises(ValueError):embedder.embed(['a'])
        with self.assertRaises(ValueError):CloudEmbedder(base_url='https://secret@host/v1',model='test',api_key='secret')

    def test_empty_large_line_and_escape(self):
        backend=self.backend()
        with self.assertRaises(ValueError):backend.search(self.library,['押金'],path='../')
        (self.library/'huge.md').write_text('甲'*1801,encoding='utf-8')
        before=self.embedder.calls
        with self.assertRaises(ValueError):build_index(self.library,self.embedder)
        self.assertEqual(self.embedder.calls,before)

    def test_response_budget_pagination_does_not_drop_candidates(self):
        for i in range(10):
            (self.library/f'long{i}.md').write_text('资料'*280,encoding='utf-8')
        backend=self.backend()
        offset=0;seen=[]
        while True:
            result=backend.search(self.library,['押金'],offset=offset,limit=10)
            self.assertLessEqual(len(json.dumps(result['matches'],ensure_ascii=False).encode()),4000)
            seen.extend(r['path'] for r in result['matches'])
            if not result['has_more']:break
            self.assertGreater(result['next_offset'],offset)
            offset=result['next_offset']
        self.assertEqual(len(seen),12)
        self.assertEqual(len(set(seen)),12)

    def test_query_model_dimension_changes_fail_instead_of_silently_truncating(self):
        backend=self.backend()
        self.embedder.embed=lambda texts:[[1,0,0]]
        with self.assertRaisesRegex(ValueError,'维度变化'):backend.search(self.library,['押金'])

    def test_changes_during_query_do_not_return_stale_sources(self):
        backend=self.backend()
        embed=self.embedder.embed
        def changing(texts):
            result=embed(texts)
            (self.library/'a.md').write_text('新版本',encoding='utf-8')
            return result
        self.embedder.embed=changing
        with self.assertRaisesRegex(ValueError,'查询期间'):backend.search(self.library,['押金'])

    def test_embedding_is_not_assumed_available_from_chat_configuration(self):
        with patch.dict('os.environ',{'XINJUE_EMBEDDING_API_KEY':'','XINJUE_EMBEDDING_MODEL':'',
                                     'XINJUE_EMBEDDING_BASE_URL':'','DEEPSEEK_API_KEY':'chat-only'}):
            with self.assertRaisesRegex(ValueError,'XINJUE_EMBEDDING'):CloudEmbedder.from_env()
