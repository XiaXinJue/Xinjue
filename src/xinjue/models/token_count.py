"""真实 tokenizer 的请求前计数；服务端模板不可见，不能冒称账单精确值。"""
import json
from functools import lru_cache
from pathlib import Path


def load_encoder(spec):
    signature = None
    if not spec.startswith('tiktoken:'):
        path = Path(spec)
        if not path.is_file():
            raise ValueError('缺少 tokenizer.json；请安装官方 tokenizer 或设置 XINJUE_TOKENIZER，程序不会退回字节估算')
        stat = path.stat()
        signature = (stat.st_mtime_ns, stat.st_size)
    return _load_encoder(spec, signature)


@lru_cache(maxsize=8)
def _load_encoder(spec, signature):
    if spec.startswith('tiktoken:'):
        import tiktoken
        name = spec[len('tiktoken:'):]
        encoder = tiktoken.encoding_for_model(name[6:]) if name.startswith('model:') else tiktoken.get_encoding(name)
        return lambda text: len(encoder.encode(text, disallowed_special=()))
    from tokenizers import Tokenizer
    path = Path(spec)
    encoder = Tokenizer.from_file(str(path))
    encoder.no_truncation()
    encoder.no_padding()
    return lambda text: len(encoder.encode(text, add_special_tokens=False).ids)


class TokenCounter:
    def __init__(self, profile):
        self.profile = profile
        try:
            self.encode = load_encoder(profile.tokenizer)
        except ImportError as exc:
            raise ValueError('缺少分词依赖，请安装 requirements-context.txt') from exc

    def count(self, messages, tools):
        # API 后端对消息/工具的格式化并不等于此 JSON；余量由 ContextWindow 另计。
        return self.encode(json.dumps({'messages': messages, 'tools': tools},
                                      ensure_ascii=False, separators=(',', ':')))

    def breakdown(self, messages, tools):
        return {'tools': self.encode(json.dumps(tools, ensure_ascii=False)),
                **{role: self.encode(json.dumps([m for m in messages if m.get('role') == role], ensure_ascii=False))
                   for role in ('system', 'user', 'assistant', 'tool')}}
