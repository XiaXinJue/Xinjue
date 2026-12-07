"""独立BGE环境适配；不下载模型、不上传文本。"""
import atexit
import json
import os
from pathlib import Path
from queue import Queue, Empty
import sys
import subprocess
from threading import Thread, Lock
from .embeddings import normalized


class LocalBGE:
    def __init__(self, model_path=None, python_path=None):
        self.model_path=Path(model_path or os.getenv('XINJUE_BGE_MODEL','models/bge-m3')).resolve()
        self.python_path=Path(python_path or os.getenv('XINJUE_BGE_PYTHON',sys.executable)).resolve()
        marker=self.model_path/'xinjue_revision.txt'
        if not self.python_path.is_file() or not marker.is_file():
            raise ValueError('本地BGE环境或模型未安装，请检查路径与版本标记')
        self.identity='local-bge-m3|'+str(self.model_path)+'|'+marker.read_text().strip()
        self.calls=0; self.input_tokens=0; self.process=None; self.lock=Lock()
        self.device=None
        atexit.register(self.close)

    def close(self):
        if self.process is not None:
            process,self.process=self.process,None
            if process.poll() is None:
                process.terminate()
            try: process.wait(timeout=10)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
            process.stdin.close(); process.stdout.close()

    def embed(self,texts):
        if not isinstance(texts,list) or not 1<=len(texts)<=32 or any(not isinstance(t,str) or not t.strip() or len(t)>4000 for t in texts):
            raise ValueError('本地embedding需1–32条非空文本，每条最多4000字符')
        with self.lock:
            if self.process is None:
                env=dict(os.environ,HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',TOKENIZERS_PARALLELISM='false')
                self.process=subprocess.Popen([str(self.python_path),'-X','utf8','-B',str(Path(__file__).with_name('bge_worker.py')),str(self.model_path)],
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8',env=env,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                self.queue=Queue()
                def read(stream,queue):
                    for line in stream: queue.put(line)
                    queue.put(None)
                Thread(target=read,args=(self.process.stdout,self.queue),daemon=True).start()
            try:
                self.process.stdin.write(json.dumps(texts,ensure_ascii=False)+'\n'); self.process.stdin.flush()
                line=self.queue.get(timeout=180)
                if line is None: raise ValueError('本地BGE进程退出，请检查环境和显存')
                result=json.loads(line)
                if result.get('error'): raise ValueError('本地BGE失败：'+result['error'])
                vectors=[normalized(v) for v in result['vectors']]
                if len(vectors)!=len(texts) or any(len(v)!=1024 for v in vectors): raise ValueError('BGE返回数量或维度异常')
                self.calls+=1; self.input_tokens+=result['tokens']; self.device=result['device']
                return vectors
            except (OSError,Empty,ValueError,KeyError,TypeError) as exc:
                self.close()
                raise ValueError('本地BGE推理失败，未上传资料：'+type(exc).__name__) from exc
