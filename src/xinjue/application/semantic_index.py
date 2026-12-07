"""装配云端embedding与本地索引；只有显式建索引操作上传资料。"""
import json
from pathlib import Path
from ..models.embeddings import CloudEmbedder
from ..knowledge.semantic import SemanticRetriever, build_index
from ..storage.session_memory import atomic_text


def index_path(library_root,path):
    path=Path(path).resolve()
    root=Path(library_root).resolve()
    if path.is_relative_to(root):raise ValueError('索引必须保存在资料目录之外')
    return path


def save_index(library_root,path,*,embedder=None):
    path=index_path(library_root,path)
    embedder=embedder or CloudEmbedder.from_env()
    from .document_import import read_sources, validate_sources
    sources=read_sources(path)
    validate_sources(library_root,sources)
    data=build_index(library_root,embedder)
    validate_sources(library_root,sources)
    data['document_sources']=sources
    path.parent.mkdir(parents=True,exist_ok=True)
    atomic_text(path,json.dumps(data,ensure_ascii=False)+'\n')
    return {'path':str(path),'files':len(data['manifest']),'chunks':len(data['chunks']),
            'calls':embedder.calls,'input_tokens':embedder.input_tokens}


def load_retriever(library_root,path,*,embedder=None,hybrid=False):
    path=index_path(library_root,path)
    try:
        if path.stat().st_size>64*1024*1024:raise ValueError('索引超过64MiB限制')
        data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,UnicodeError,json.JSONDecodeError):
        raise ValueError('语义索引不存在或损坏，请显式建索引') from None
    if not isinstance(data,dict):raise ValueError('索引格式错误')
    retriever = ImportedRetriever(data,embedder or CloudEmbedder.from_env())
    if hybrid:
        if retriever.method != 'local_embedding':
            raise ValueError('Hybrid search requires local BGE-M3')
        retriever.hybrid = True
        retriever.method = 'hybrid_local'
    return retriever


class ImportedRetriever(SemanticRetriever):
    def __init__(self,index,embedder):
        super().__init__(index,embedder)
        self.method='local_embedding' if embedder.identity.startswith('local-bge-m3|') else 'cloud_embedding'
    def search(self, root, keywords, path='.', mode='any', offset=0, limit=5):
        from .document_import import validate_sources
        validate_sources(root,self.index.get('document_sources',{}))
        result=super().search(root,keywords,path,mode,offset,limit)
        validate_sources(root,self.index.get('document_sources',{}))
        gaps = {name: row["missing_pages"] for name, row in self.index.get("document_sources", {}).items()
                if row.get("missing_pages") and (path == "." or name == path)}
        if gaps:
            result["coverage_gaps"] = gaps
        for match in result['matches']:
            source=self.index.get('document_sources',{}).get(match['path'])
            if source:
                match['original_path']=source['source']
                match['original_sha256']=source['source_sha256']
        result['retrieval_method']=self.method
        return result
