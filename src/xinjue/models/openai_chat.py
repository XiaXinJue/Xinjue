"""DeepSeek模型接口适配与响应类型。"""
from openai import AsyncOpenAI, OpenAI
from openai.types.chat import ChatCompletionMessage
from dataclasses import dataclass

from ..settings import get_api_key
from .profile import current_profile
import os

@dataclass
class ModelResult:
    """一次模型请求的返回数据：消息、用量、模型名和结束原因。"""
    message: ChatCompletionMessage
    usage: dict | None
    model: str
    finish_reason: str

def _client_options(profile):
    key = get_api_key() if profile.api_key_env == 'DEEPSEEK_API_KEY' else os.getenv(profile.api_key_env, '').strip()
    if not key:
        raise ValueError('请配置模型指定的 API key 环境变量')
    return dict(
        api_key=key,
        base_url=profile.base_url,
        timeout=60.0,
        max_retries=0,
    )


async def stream_chat(messages, *, max_output_tokens, web_search=False, thinking=False, observe=None):
    """Stream text only. Closing the generator also closes the HTTP request."""
    profile = current_profile()
    if (web_search or thinking) and (profile.provider != 'deepseek' or profile.model != 'deepseek-flash'):
        raise ValueError('聊天增强选项需要 DeepSeek deepseek-flash 模型')
    options = {}
    if profile.provider == 'deepseek':
        options['extra_body'] = {'thinking': {'type': 'enabled' if thinking else 'disabled'}}
    if web_search:
        options['tools'] = [{'type': 'deepseek_web_search'}, {'type': 'deepseek_read_url'}]
    async with AsyncOpenAI(**_client_options(profile)) as client:
        stream = await client.chat.completions.create(
            model=profile.model, messages=messages, max_tokens=max_output_tokens, stream=True,
            **options)
        async with stream:
            async for chunk in stream:
                if chunk.choices:
                    choice = chunk.choices[0]
                    if observe:
                        observe(choice.model_dump(exclude_none=True))
                    yield choice.delta.content or '', choice.finish_reason


def chat(
    messages: list[dict],
    tools: list[dict],
    *,
    max_output_tokens: int,
    thinking: bool = False,
    json_output: bool = False,
    tool_choice: str | None = None,
) -> ModelResult:
    """发送一次非流式模型请求。

    messages为完整输入历史；tools为空时省略工具定义；max_output_tokens
    限制输出长度。返回ModelResult，API异常交给应用服务处理。"""
    profile = current_profile()
    client = OpenAI(**_client_options(profile))

    response = client.chat.completions.create(
        model=profile.model,
        messages=messages,
        **({"tools": tools} if tools else {}),
        **({'tool_choice': tool_choice} if tools and tool_choice is not None else {}),
        max_tokens=max_output_tokens,
        stream=False,
        **({'response_format': {'type': 'json_object'}} if json_output else {}),
        **({'reasoning_effort': 'low'} if thinking else {}),
        **({'extra_body': {"thinking": {"type": "enabled" if thinking else "disabled"}}}
           if profile.provider == 'deepseek' else {}),
    )

    choice = response.choices[0]

    return ModelResult(
        message=choice.message,
        usage=(
            response.usage.model_dump(exclude_none=True)
            if response.usage is not None
            else None
        ),
        model=response.model,
        finish_reason=choice.finish_reason,
    )


def review_chat(messages, tools, *, max_output_tokens, thinking=False):
    """复核专用配置；主调查/摘要保持原模式，复核不用工具或历史推理。"""
    return chat(messages, tools, max_output_tokens=max_output_tokens, thinking=thinking, json_output=True)
