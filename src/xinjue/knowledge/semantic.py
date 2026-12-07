"""本地版本化向量索引；云端向量函数通过依赖注入提供。"""
import math
import json
from pathlib import Path
from .documents import snapshot
from .files import TextLibrary, resolve_path


def library_snapshot(root):
    library=TextLibrary(root)
    offset=0
    files={}
    while True:
        page=library.list_files(recursive=True,offset=offset,limit=50)
        if not page['scan_complete'] or page['skipped_links']:
            raise ValueError('资料扫描不完整或包含跳过的链接，请缩小资料目录')
        for row in page['entries']:
            if row['type']=='file':
                files[row['path']]=snapshot(root,row['path'])
        if len(files)>100:
            raise ValueError('首版语义索引最多100份资料，请缩小目录')
        if not page['has_more']:
            return files
        offset=page['next_offset']


def chunks_for(files):
    chunks=[]
    for path,(lines,digest) in sorted(files.items()):
        start=0
        while start<len(lines):
            end=start
            length=0
            while end<len(lines) and end-start<30 and length+len(lines[end])+1<=1800:
                length+=len(lines[end])+1
                end+=1
            if end==start:
                raise ValueError('单行超过1800字符，请先拆分资料')
            text='\n'.join(lines[start:end])
            if text.strip():
                chunks.append({'path':path,'sha256':digest,'start_line':start+1,'end_line':end,'text':text})
            start=end
    if len(chunks)>500:
        raise ValueError('首版语义索引最多500个片段，请缩小目录')
    return chunks


def build_index(root, embedder):
    files=library_snapshot(root)
    chunks=chunks_for(files)
    for start in range(0,len(chunks),32):
        batch=chunks[start:start+32]
        vectors=embedder.embed([c['text'] for c in batch])
        if len(vectors)!=len(batch):raise ValueError('embedding数量错误')
        for chunk,vector in zip(batch,vectors):chunk['vector']=vector
    dimensions={len(c['vector']) for c in chunks}
    if len(dimensions)>1:raise ValueError('embedding跨批次维度变化，索引未保存')
    if {p:v[1] for p,v in library_snapshot(root).items()}!={p:v[1] for p,v in files.items()}:
        raise ValueError('建索引期间资料发生变化，索引未保存')
    return {'version':1,'root':str(Path(root).resolve()),'embedding_identity':embedder.identity,
            'manifest':{p:v[1] for p,v in files.items()},'chunks':chunks}


class SemanticRetriever:
    hybrid=False
    method='cloud_embedding'
    def __init__(self,index,embedder):
        self.index=index
        self.embedder=embedder

    def search(self,root,keywords,path='.',mode='any',offset=0,limit=5):
        if (not isinstance(keywords,list) or not 1<=len(keywords)<=8
            or any(not isinstance(k,str) or not k.strip() or len(k)>80 for k in keywords)
            or mode not in ('any','all') or type(offset) is not int or offset<0
            or type(limit) is not int or not 1<=limit<=10):
            raise ValueError('语义检索参数无效')
        if mode=='all':raise ValueError('语义模式不支持同一行all匹配；请使用any或切换关键词检索')
        target=resolve_path(root,path)
        if not target.exists():raise ValueError('检索路径不存在')
        index=self.index
        if (index.get('version')!=1 or index.get('root')!=str(Path(root).resolve())
            or index.get('embedding_identity')!=self.embedder.identity):
            raise ValueError('索引目录或embedding服务/模型不匹配，请重建')
        files=library_snapshot(root)
        if index.get('manifest')!={p:v[1] for p,v in files.items()}:
            raise ValueError('资料已新增、修改或删除，请显式重建语义索引；本次未调用云端')
        # 缓存只存向量，返回原文始终从当前文件重新读取。
        expected=chunks_for(files)
        actual=index.get('chunks')
        if not isinstance(actual,list) or len(actual)!=len(expected):raise ValueError('索引片段损坏，请重建')
        dimensions=set()
        for row,source in zip(actual,expected):
            if any(row.get(k)!=v for k,v in source.items()):raise ValueError('索引来源或片段损坏，请重建')
            vector=row.get('vector')
            if (not isinstance(vector,list) or not 1<=len(vector)<=8192
                or any(type(v) not in (int,float) or not math.isfinite(v) for v in vector)
                or not math.isclose(math.hypot(*vector),1,rel_tol=1e-5)):
                raise ValueError('索引向量损坏，请重建')
            dimensions.add(len(vector))
        if len(dimensions)>1:raise ValueError('索引维度不一致')
        candidates=[r for r in actual if resolve_path(root,r['path'])==target or target.is_dir() and resolve_path(root,r['path']).is_relative_to(target)]
        if not candidates:return self._result([],False,None,len(files))
        vector=self.embedder.embed([' '.join(keywords)])[0]
        if len(vector)!=len(candidates[0]['vector']):raise ValueError('查询向量维度变化，请重建索引')
        if {p:v[1] for p,v in library_snapshot(root).items()}!=index['manifest']:
            raise ValueError('查询期间资料发生变化，请重建索引后重试')
        ranked=sorted(candidates,key=lambda r:(-sum(a*b for a,b in zip(vector,r['vector'])),r['path'],r['start_line']))
        if self.hybrid:
            from .hybrid import fuse
            results = fuse(ranked, ' '.join(keywords))
        else:
            results = [(row, sum(a*b for a,b in zip(vector,row['vector'])), {}) for row in ranked]
        matches=[]
        for row, score, details in results[offset:offset+limit]:
            lines=files[row['path']][0]
            text='\n'.join(f'{i+1}: {lines[i]}' for i in range(row['start_line']-1,row['end_line']))
            match=({k:row[k] for k in ('path','sha256','start_line','end_line')} |
                   {'content':text[:600],'excerpt_truncated':len(text)>600,
                    'score':round(score,6), **details})
            if len(json.dumps(matches+[match],ensure_ascii=False).encode('utf-8'))>4000:
                if not matches:raise ValueError('单条语义结果超过返回预算，请缩短路径')
                break
            matches.append(match)
        more=offset+len(matches)<len(ranked)
        return self._result(matches,more,offset+len(matches) if more else None,len(files))

    @staticmethod
    def _result(matches,more,next_offset,count):
        return {'ok':True,'matches':matches,'has_more':more,'next_offset':next_offset,
                'scan_complete':False,'index_current':True,'files_read':count,'errors':[],'error_count':0,
                'index_files_checked':count,'retrieval_method':'cloud_embedding',
                'note':'files_read 是校验索引版本的文件数。matches 仅为候选摘要。回答覆盖范围时仅列实际回读的文件与行号；其余文件是否含相关规定仍待核对。'}
