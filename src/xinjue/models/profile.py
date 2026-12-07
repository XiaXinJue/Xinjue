"""模型身份与容量配置；厂商识别不等于猜测 tokenizer。"""
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlparse

from ..paths import PROJECT_ROOT


def identify_provider(base_url):
    host = urlparse(base_url).hostname
    return {'api.deepseek.com': 'deepseek', 'api.openai.com': 'openai',
            'api.anthropic.com': 'anthropic'}.get(host, 'custom')


@dataclass(frozen=True)
class ModelProfile:
    model: str = 'deepseek-flash'
    base_url: str = 'https://api.deepseek.com'
    provider: str = 'auto'
    context_tokens: int | None = None
    tokenizer: str = ''
    api_key_env: str = ''

    def __post_init__(self):
        parsed = urlparse(self.base_url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('模型地址需要不含凭据和查询参数的 HTTPS URL')
        provider = identify_provider(self.base_url) if self.provider == 'auto' else self.provider
        if provider not in ('deepseek', 'openai', 'custom'):
            raise ValueError('当前支持 OpenAI 兼容 Chat Completions；原生 Anthropic 协议尚未接入')
        object.__setattr__(self, 'provider', provider)
        if self.context_tokens is None and provider == 'deepseek' and self.model in ('deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-flash'):
            object.__setattr__(self, 'context_tokens', 1_000_000)
        if not self.model.strip() or type(self.context_tokens) is not int or self.context_tokens <= 0:
            raise ValueError('模型名不能为空，未知模型须显式配置正整数上下文 token 容量')
        tokenizer = self.tokenizer
        if not tokenizer:
            if provider == 'deepseek' and self.model in ('deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-flash'):
                tokenizer = str(PROJECT_ROOT / 'data/tokenizers/deepseek-v4/tokenizer.json')
            elif provider == 'openai':
                tokenizer = 'tiktoken:model:' + self.model
            else:
                raise ValueError('未知模型必须显式配置 tokenizer，不能套用其他厂商的分词器')
        object.__setattr__(self, 'tokenizer', tokenizer)
        if not self.api_key_env:
            object.__setattr__(self, 'api_key_env', {'deepseek': 'DEEPSEEK_API_KEY',
                'openai': 'OPENAI_API_KEY', 'custom': 'XINJUE_API_KEY'}[provider])

    @classmethod
    def from_env(cls):
        model = os.getenv('XINJUE_MODEL', 'deepseek-flash')
        url = os.getenv('XINJUE_BASE_URL', 'https://api.deepseek.com')
        capacity = os.getenv('XINJUE_CONTEXT_TOKENS')
        known = identify_provider(url) == 'deepseek' and model in ('deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-flash')
        if not capacity and not known:
            raise ValueError('更换模型时必须设置 XINJUE_CONTEXT_TOKENS 或 --context-tokens')
        return cls(model, url, os.getenv('XINJUE_PROVIDER', 'auto'), int(capacity or 1_000_000),
                   os.getenv('XINJUE_TOKENIZER', ''), os.getenv('XINJUE_API_KEY_ENV', ''))


_active = ContextVar('xinjue_model_profile', default=None)


def current_profile():
    return _active.get() or ModelProfile.from_env()


@contextmanager
def model_scope(profile):
    token = _active.set(profile)
    try:
        yield
    finally:
        _active.reset(token)
