"""Tool-free conversational turns and interruptible model streaming."""
import asyncio
from contextlib import aclosing
from threading import Lock

from ..core.context_window import ContextWindow
from ..models.openai_chat import stream_chat
from ..models.profile import current_profile
from ..models.token_count import TokenCounter


def chat_messages(rows, run_id, policy, *, web_search=False, directory=None):
    prefix = [{'role': 'system', 'content': '你是 Xinjue。根据当前对话回答，不访问资料库、文件或其他会话。'}]
    if web_search:
        prefix[0]['content'] += ('本轮可以联网。事实依据不足时，请搜索或阅读来源页面，包括追问时。'
                                 '区分没有找到证据与来源明确否定；不要把未知写成确定结论。')
    prior = []
    for row in rows:
        if row.get('turn_id') == run_id and row['role'] == 'user':
            question = {'role': 'user', 'content': row['text']}
            if row.get('image_id'):
                question['image_id'] = row['image_id']
            break
        if row['role'] in ('user', 'assistant') and row.get('text'):
            previous = {'role': row['role'], 'content': row['text']}
            if row.get('image_id'):
                previous['image_id'] = row['image_id']
            if row.get('server_tool_calls') and current_profile().provider == 'deepseek':
                previous['server_tool_calls'] = row['server_tool_calls']
            prior.append(previous)
    else:
        raise ValueError('未找到本轮聊天问题')
    profile = current_profile()
    window = ContextWindow(policy, TokenCounter(profile) if policy.token_mode else None, profile.context_tokens)

    def request(start):
        return prefix + prior[start:] + [question]

    def fits(start):
        messages = request(start)
        budget = window.check(messages, [])
        images = sum('image_id' in m for m in messages)
        if not images:
            return budget['allowed']
        if not policy.token_mode:
            return False
        # Images are resized to 1536px. Reserve a conservative allowance per image.
        return images <= 12 and budget['budgeted_input_tokens'] + images * 4096 <= budget['input_limit_tokens']

    if not fits(len(prior)):
        raise ValueError('本条消息超出聊天上下文预算，请缩短后再发送。')
    # Drop the oldest exchanges as units. Only user-visible text enters the request.
    starts = [i for i, msg in enumerate(prior) if msg['role'] == 'user'] + [len(prior)]
    low, high = 0, len(starts) - 1
    while low < high:
        mid = (low + high) // 2
        if fits(starts[mid]):
            high = mid
        else:
            low = mid + 1
    result = request(starts[low])
    for message in result:
        if 'image_id' in message:
            from .media import visual_content
            if profile.provider != 'deepseek' or profile.model != 'deepseek-flash':
                raise ValueError('图片聊天需要 DeepSeek Flash')
            message['content'] = visual_content(directory, message.pop('image_id'), message['content'])
    return result


class ChatStream:
    def __init__(self, on_text=None, *, web_search=False, thinking=False):
        self.web_search = web_search
        self.thinking = thinking
        self.metadata = {}
        self.stage = '正在生成回答'

        self._on_text = on_text
        self._lock = Lock()
        self._text = ''
        self._task = None
        self._stopped = False
        self._closed = False

    @property
    def text(self):
        with self._lock:
            return self._text

    def stop(self):
        with self._lock:
            if self._closed:
                return False
            if self._stopped:
                return True
            self._stopped = True
            if self._task:
                self._task.get_loop().call_soon_threadsafe(self._task.cancel)
            return True

    def observe(self, choice):
        event = choice.get('server_tool_event') or {}
        if event.get('type') == 'call_started':
            self.stage = '正在检索或阅读网页'
        delta = choice.get('delta', {})
        if delta.get('reasoning_content'):
            self.stage = '正在思考'
            self.metadata['reasoning_content'] = self.metadata.get('reasoning_content', '') + delta['reasoning_content']
        if delta.get('content'):
            self.stage = '正在生成回答'
        for key in ('server_tool_calls', 'annotations'):
            if delta.get(key):
                self.metadata[key] = delta[key]
        if choice.get('finish_reason') == 'content_filter':
            with self._lock:
                self._text = ''
                self.metadata.clear()
            raise ValueError('服务端内容审核已终止本轮回答。')

    async def receive(self, messages, output_tokens):
        with self._lock:
            if self._stopped:
                self._closed = True
                return 'stopped'
            self._task = asyncio.current_task()
        reason = None
        try:
            options = {}
            if self.web_search or self.thinking:
                options = dict(web_search=self.web_search, thinking=self.thinking, observe=self.observe)
            async with aclosing(stream_chat(messages, max_output_tokens=output_tokens, **options)) as stream:
                async for delta, finish in stream:
                    with self._lock:
                        if self._stopped:
                            break
                        self._text += delta
                    if delta and self._on_text:
                        self._on_text(delta)
                    if finish is not None:
                        reason = finish
                        break
        except asyncio.CancelledError:
            with self._lock:
                if not self._stopped:
                    raise
        finally:
            with self._lock:
                self._task = None
                self._closed = True
                stopped = self._stopped
        if stopped:
            return 'stopped'
        if reason == 'length':
            return 'truncated'
        if reason != 'stop' or not self.text.strip():
            raise ValueError('模型流未返回完整回答。')
        return 'completed'
