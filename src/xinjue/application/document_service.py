"""显式选择单个文件的云端问答；向量索引仍通过既有检索接口扩展。"""
import hashlib
import time
from pathlib import Path
from openai import NotFoundError, APIStatusError
from ..core.context_policy import DEFAULT_POLICY
from ..storage.document_registry import DocumentRegistry
from ..models.deepseek_files import FileUnavailableError

TEXT = {'.txt', '.md', '.csv', '.json', '.xlsx', '.xls', '.epub', '.mobi', '.py', '.js', '.html', '.xml'}
DOCUMENT = {'.pdf', '.doc', '.docx', '.ppt', '.pptx', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.tiff', '.tif'}


CONTINUE_DOCUMENT = '继续生成'


def continuation_turn(rows, document):
    """Find the latest saved response for this document and reading mode."""
    if document:
        for i in range(len(rows) - 1, 0, -1):
            answer, question = rows[i], rows[i - 1]
            if (answer['role'] == 'assistant' and question.get('document') == document
                    and question.get('turn_id') == answer.get('turn_id')
                    and answer.get('status') not in ('error', 'interrupted')
                    and answer.get('document_issue') != 'status_explained'):
                return answer['turn_id'] if answer.get('status') == 'truncated' else None
    return None


def ask_document(directory, backend, path, question, *, mode='text', max_output_tokens=DEFAULT_POLICY.output_tokens, new_conversation=False, retry_upload=False, run_id=None, continue_from=None):
    if not isinstance(question, str) or not question.strip():
        raise ValueError('文档问题不能为空')
    if mode not in ('text', 'rich'):
        raise ValueError('阅读方式须为 text 或 rich')
    if type(new_conversation) is not bool or type(retry_upload) is not bool:
        raise ValueError('会话和上传控制参数须为布尔值')
    if len(question) > 60000:
        raise ValueError('问题过长，请缩短后重试')
    target = Path(path).expanduser().resolve(strict=True)
    if not target.is_file():
        raise ValueError('请选择文件')
    suffix = target.suffix.lower()
    if suffix not in TEXT | DOCUMENT:
        raise ValueError('当前云端文档入口不支持此文件类型')
    purpose = 'user_data' if suffix in TEXT else ('rich_layout_recognition' if mode == 'rich' else 'text_recognition')
    cap = (32 if suffix in TEXT else 100) * 1024 * 1024
    registry = DocumentRegistry(directory)
    # 同一个句柄计算指纹并上传；上传后再次核对，拒绝将变化内容绑定到旧指纹。
    with target.open('rb') as stream:
        digest = hashlib.sha256()
        size = 0
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(chunk)
            if size > cap:
                raise ValueError('文件超过云端上传大小限制；请拆分资料或使用后续向量检索后端')
            digest.update(chunk)
        if not size:
            raise ValueError('文件为空')
        sha = digest.hexdigest()
        key = hashlib.sha256((backend.scope + ':' + purpose + ':' + sha).encode()).hexdigest()
        record = registry.records.get(key)
        pending = (record or {}).get('pending_turn')
        if continue_from is not None:
            if continue_from != pending or not record or new_conversation:
                raise ValueError('文件版本或待续写的回答已变化，请查看当前会话。')
            question = '从上一条未完成回答的断点接着写，完成原问题。直接给出后续正文，避免重复已有段落。'
        history = [] if new_conversation or not record else record.get('conversation', [])
        if sum(len(m['content']) for m in history) + len(question) > 60000:
            raise ValueError('本文件对话已达到本地文字上限；请使用 /document-new 明确开始新对话。旧记录保留在会话日志中')
        if record and record['status'] == 'uncertain':
            if not retry_upload:
                raise ValueError('上次上传结果未确认，已阻止重复上传；核查云端后可用 /document-retry 明确允许再次上传，可能重复计费')
            registry.put(key, dict(record, status='retry_authorized'))
            record = None
        if record and record['status'] == 'ready':
            if record.get('expires_at', float('inf')) <= time.time():
                record = None
            else:
                try:
                    backend.retrieve(record['file_id'])
                except (NotFoundError, FileUnavailableError):
                    record = None
        if not record or record['status'] != 'ready':
            record = {'path': str(target), 'filename': target.name, 'sha256': sha,
                      'purpose': purpose, 'bytes': size, 'status': 'uncertain', 'created_at': time.time(),
                      'conversation': history, 'pending_turn': pending}
            registry.put(key, record)
            stream.seek(0)
            try:
                uploaded = backend.upload(stream, purpose)
            except APIStatusError as exc:
                # 这些明确拒绝上传的响应可在纠正后重试；传输错误与服务端错误保留未确认状态。
                if exc.status_code in (400, 401, 402, 403, 413, 429):
                    registry.put(key, dict(record, status='failed', error_type=type(exc).__name__))
                raise
            stream.seek(0)
            verify = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                verify.update(chunk)
            if verify.hexdigest() != sha:
                raise ValueError('上传期间文件发生变化；结果未确认，请核查云端记录')
            if not isinstance(uploaded.get('id'), str) or not uploaded['id'].startswith('file-'):
                raise ValueError('上传返回了无效文件编号')
            record = dict(record, status='ready', file_id=uploaded['id'])
            if uploaded.get('expires_at') is not None:
                record['expires_at'] = uploaded['expires_at']
            registry.put(key, record)
    result = backend.answer(record['file_id'], question.strip(), target.name, max_output_tokens, history=history)
    if not isinstance(result.get('answer'), str) or not result['answer'].strip():
        raise ValueError('云端没有返回有效回答')
    truncated = result.get('finish_reason') == 'length'
    if continue_from:
        conversation = history[:-1] + [{'role': 'assistant', 'content': history[-1]['content'] + result['answer']}]
    else:
        conversation = history + [{'role': 'user', 'content': question.strip()},
                                  {'role': 'assistant', 'content': result['answer']}]
    record = dict(record, path=str(target), filename=target.name,
                  conversation=conversation, pending_turn=run_id if truncated else None,
                  last_usage=result.get('usage'))
    registry.put(key, record)
    return dict(result, document=record, budget={'cloud_document_tokens': None,
                'preflight_complete': False, 'prior_turns': len(history)//2, 'note': '文件展开后的输入量未知，以服务端实际 usage 为准；每次仅附带本次文件。'})


def previous_document_error(rows, run_id, question):
    """Resolve a short status follow-up against the immediately preceding visible answer."""
    if not isinstance(question, str) or question.strip().rstrip('？?。！!') not in {
        '什么意思', '这是什么意思', '这是什么原因', '为什么失败', '为什么失败了', '为什么停止了', '为什么没完成'
    }:
        return None
    for index, row in enumerate(rows):
        if row.get('turn_id') == run_id and row['role'] == 'user' and index:
            previous = rows[index - 1]
            if previous.get('status') == 'truncated' and previous.get('document_issue') == 'output_limit':
                return '上一轮达到了单次输出上限。已保存的正文可以阅读，选择「继续生成」可接着写。'
            if (previous['role'] == 'assistant' and previous.get('status') == 'error'
                    and previous['text'].startswith('文档问答停止：')):
                return '你看到的是上一轮的运行提示。' + previous['text'].removeprefix('文档问答停止：')
    return None


def document_error(exc):
    """用户可操作的失败说明，不展示服务端原始请求或凭据。"""
    if isinstance(exc, (ValueError, FileNotFoundError)):
        return str(exc)
    if isinstance(exc, APIStatusError):
        code = getattr(exc, 'code', None)
        if code == 'context_length_exceeded':
            return '云端上下文超限；请开始新的文档对话或使用更小文件。本次未自动重试。'
        return {400: '云端拒绝文件或请求格式，请检查文件是否加密、损坏或超过文档限制。',
                401: 'API 凭据无效，请检查配置。', 402: '云端余额不足。',
                403: '当前账号没有访问权限。', 404: '云端文件或模型不存在，请重选文件后再试。',
                413: '云端文件大小超限，请使用更小文件。',
                429: '云端限流，请稍后手动重试。'}.get(exc.status_code,
                '云端服务暂时失败；未自动重试。若上传结果未确认，请先核查。')
    return '连接或本地处理失败（' + type(exc).__name__ + '）；未自动重试，请检查运行记录。'
