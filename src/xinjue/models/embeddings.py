"""显式配置的云端embedding适配；不复用聊天密钥，不记录正文或密钥。"""
import math
import os
from urllib.parse import urlsplit
from openai import OpenAI


def normalized(vector):
    if (not isinstance(vector, list) or not vector or len(vector)>8192
        or any(type(v) not in (int,float) or not math.isfinite(v) for v in vector)):
        raise ValueError('embedding向量无效')
    norm=math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        raise ValueError('embedding向量范数无效')
    return [v/norm for v in vector]


class CloudEmbedder:
    def __init__(self, *, base_url, model, api_key, client=None):
        url=urlsplit(base_url)
        if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('embedding服务必须使用无凭据、无查询参数的HTTPS URL')
        if not model.strip() or not api_key.strip():
            raise ValueError('需要embedding模型及独立API密钥')
        self.identity=base_url.rstrip('/')+'|'+model
        self.model=model
        self.client=client or OpenAI(base_url=base_url,api_key=api_key,timeout=30,max_retries=0)
        self.calls=0
        self.input_tokens=0

    @classmethod
    def from_env(cls):
        values=[os.getenv(k,'').strip() for k in ('XINJUE_EMBEDDING_BASE_URL','XINJUE_EMBEDDING_MODEL','XINJUE_EMBEDDING_API_KEY')]
        if not all(values):
            raise ValueError('请配置XINJUE_EMBEDDING_BASE_URL、XINJUE_EMBEDDING_MODEL和XINJUE_EMBEDDING_API_KEY')
        return cls(base_url=values[0],model=values[1],api_key=values[2])

    def embed(self, texts):
        if not texts or len(texts)>32 or any(not isinstance(t,str) or not t.strip() or len(t)>4000 for t in texts):
            raise ValueError('embedding批次需1–32条非空文本，每条最多4000字符')
        try:
            response=self.client.embeddings.create(model=self.model,input=texts,encoding_format='float')
        except Exception:
            raise ValueError('embedding服务调用失败；未记录服务异常正文，请检查配置、额度或网络') from None
        self.calls+=1
        rows=sorted(response.data,key=lambda r:r.index)
        if [r.index for r in rows]!=list(range(len(texts))):
            raise ValueError('embedding返回数量或序号错误')
        vectors=[normalized(r.embedding) for r in rows]
        if len({len(v) for v in vectors})!=1:
            raise ValueError('embedding维度不一致')
        self.input_tokens+=getattr(response.usage,'prompt_tokens',0) or 0
        return vectors
