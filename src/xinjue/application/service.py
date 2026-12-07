"""界面无关的任务入口：协调会话、检索、Agent 和持久化，不读写终端。"""
import asyncio
from dataclasses import dataclass
from functools import partial
from .chat import ChatStream, chat_messages
from .report_review import ReportReviewer
from ..storage import conversation
from pathlib import Path
from threading import Lock

from ..core.agent import run_turn
from ..core.context_policy import DEFAULT_POLICY
from ..core.task_policy import DEFAULT_TASK_POLICY
from ..storage.session_memory import Session, SESSIONS_DIR, list_sessions, read_session, search_memory
from ..storage.trace import Trace
from ..tools.registry import create_registry, TOOLS
from ..paths import PROJECT_ROOT
from ..models.profile import model_scope
from ..models.profile import current_profile
from ..storage.context_archive import ContextArchive
from ..tools.context_history import SEARCH_HISTORY_TOOL, READ_HISTORY_TOOL


@dataclass(frozen=True)
class TurnResult:
    """一次提交的结果；status表示运行状态，不代表答案事实已核验。"""
    answer: str
    status: str
    session_id: str
    run_id: str
    trace_path: Path
    error_type: str | None = None
    observer_errors: tuple[str, ...] = ()
    document_issue: str | None = None


@dataclass(frozen=True)
class SessionInfo:
    """供界面展示的会话快照，不暴露可变存储状态。"""
    session_id: str
    notes_path: Path
    status: str


class AgentService:
    """每个实例管理一个当前会话；通过非阻塞锁拒绝重复提交或运行中切换。"""

    def __init__(self, *, session_root=None, on_event=None, runs_root=None, library_root=None, output_root=None, context_policy=None, task_policy=None, document_retriever=None, data_root=None, legacy_root=None, review_reports=True, model_profile=None):
        """指定存储目录及事件回调；构造时不打开会话、不调用模型。

        on_event接收独立事件字典，在任务执行线程同步调用。桌面界面应将其
        转发至界面线程；此同步服务本身不提供后台线程或取消令牌。
        """
        if data_root is not None and (session_root is not None or runs_root is not None):
            raise ValueError("data_root 不能与 session_root/runs_root 同时设置")
        if type(review_reports) is not bool:
            raise ValueError("review_reports 必须是布尔值")
        self.review_reports = review_reports
        self.data_root = Path(data_root).resolve() if data_root is not None else None
        self.legacy_root = Path(legacy_root).resolve() if legacy_root is not None else None
        self._library_override = library_root
        self._output_override = output_root
        self.session_root = (self.data_root / "sessions" if self.data_root is not None
                             else Path(session_root) if session_root is not None else SESSIONS_DIR)
        self.runs_root = runs_root
        self.context_policy = context_policy
        self.model_profile = model_profile
        self.task_policy = task_policy or DEFAULT_TASK_POLICY
        self.document_retriever = document_retriever
        self.tool_registry = create_registry(library_root, output_root, retriever=document_retriever) if library_root is not None or output_root is not None or document_retriever is not None else None
        self.on_event = on_event
        self.session = None
        self._lock = Lock()

    def session_worker(self, session_id):
        """Independent execution state, sharing only configuration and the retrieval backend."""
        worker = AgentService(
            data_root=self.data_root, legacy_root=self.legacy_root,
            session_root=self.session_root if self.data_root is None else None,
            runs_root=self.runs_root if self.data_root is None else None,
            library_root=self._library_override, output_root=self._output_override,
            context_policy=self.context_policy, task_policy=self.task_policy, model_profile=self.model_profile,
            review_reports=self.review_reports, document_retriever=self.document_retriever)
        worker.open_session(session_id)
        return worker

    def open_session(self, session_id=None):
        """创建或恢复会话并返回Session；切换失败时保留原会话。"""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("任务进行中，不能切换会话")
        try:
            if self.session and self.session.session_id == session_id:
                return self.session
            selected_root = self._session_location(session_id)
            replacement = Session(session_id, root=selected_root)
            try:
                conversation.recover_turn(replacement)
                if self.data_root is not None:
                    saved = replacement.state.get("paths", {})
                    library = Path(self._library_override or saved.get("library_root") or PROJECT_ROOT / "workspace").resolve()
                    output = Path(self._output_override or saved.get("output_root") or replacement.directory / "outputs").resolve()
                    runs = replacement.directory / "runs"
                    registry = create_registry(library, output, retriever=self.document_retriever)
                    paths = {"library_root": str(library), "output_root": str(output), "runs_root": str(runs)}
                    conversation.preserve_source_paths(replacement, saved, paths)
                    replacement.state["paths"] = paths
                    replacement.save()
            except Exception:
                replacement.close()
                raise
            if self.session:
                self.session.close()
            self.session = replacement
            if self.data_root is not None:
                self.tool_registry = registry
                self.runs_root = runs
            return replacement
        finally:
            self._lock.release()

    def session_info(self):
        """返回当前会话的只读展示快照。"""
        if self.session is None:
            raise ValueError("请先打开会话")
        return SessionInfo(self.session.session_id,
                           self.session.directory / "SESSION.md",
                           self.session.state["status"])

    def storage_paths(self):
        """提供当前路径供终端展示，不暴露可变状态。"""
        if self.session is None:
            raise ValueError("请先打开会话")
        return dict(self.session.state.get("paths", {}), session_root=str(self.session.root))

    def _session_location(self, session_id):
        if session_id and self.legacy_root and not (self.session_root / session_id / "state.json").is_file():
            if (self.legacy_root / session_id / "state.json").is_file():
                return self.legacy_root
        return self.session_root

    def read_session(self, session_id):
        """Return stored state without taking a writer lock or changing the active session."""
        return read_session(self._session_location(session_id), session_id)

    def manage_session(self, session_id, action, *, title=None):
        if action not in ("rename", "trash", "restore") or not session_id:
            raise ValueError("会话操作或编号无效")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("任务进行中，请等待完成")
        try:
            active = self.session is not None and self.session.session_id == session_id
            target = self.session if active else Session(session_id, root=self._session_location(session_id), metadata_only=True)
            try:
                if action == "rename":
                    if target.trash_marker.exists() or not isinstance(title, str):
                        raise ValueError("请恢复会话后提供有效标题")
                    target.rename(title)
                else:
                    target.set_trashed(action == "trash")
                if active and action == "trash":
                    self.session = None
            finally:
                if target is not self.session:
                    target.close()
        finally:
            self._lock.release()

    def sessions(self, *, trashed=False):
        """按最近更新时间返回当前目录的会话列表，不打开会话。"""
        items = list_sessions(self.session_root, trashed=trashed)
        if self.legacy_root is not None and self.legacy_root != self.session_root:
            seen = {item["session_id"] for item in items}
            items += [dict(item, legacy=True) for item in list_sessions(self.legacy_root, trashed=trashed)
                      if item["session_id"] not in seen]
        return sorted(items, key=lambda item: item["updated_at"], reverse=True)

    def search(self, query):
        """本地检索本目录的历史片段，不调用模型。"""
        return search_memory(query, root=self.session.root if self.session else self.session_root)

    def notes(self):
        """读取当前会话的说明文档；没有打开会话时抛ValueError。"""
        if self.session is None:
            raise ValueError("请先打开会话")
        return (self.session.directory / "SESSION.md").read_text(encoding="utf-8")

    @staticmethod
    def conversation_history(session):
        return conversation.messages_for(session)

    def _source_paths(self):
        saved = self.session.state.get('paths', {}) if self.data_root is not None else {}
        return {
            'library_root': str(Path(saved.get('library_root') or self._library_override or PROJECT_ROOT / 'workspace').resolve()),
            'output_root': str(Path(saved.get('output_root') or self._output_override or PROJECT_ROOT / 'outputs').resolve()),
        }

    def preferred_mode(self):
        return conversation.preferred_mode(self.session, self.conversation_history(self.session))

    def continuation_turn(self):
        from .document_service import continuation_turn
        return continuation_turn(self.conversation_history(self.session), self.current_document())

    def enqueue_question(self, run_id, question, mode="work", continue_from=None, *, document=None, image_id=None):
        conversation.enqueue_turn(self.session, run_id, question, self._source_paths() if mode == "work" else {},
                                  (document or self.current_document()) if mode == "work" else None, mode, continue_from, image_id=image_id)

    def _start_turn(self, question, document=None, run_id=None, mode="work", continue_from=None):
        trace = Trace(session=self.session, on_event=self.on_event, runs_root=self.runs_root, run_id=run_id)
        conversation.begin_turn(self.session, trace.run_id, question, self._source_paths() if mode == "work" else {},
                                document=document, mode=mode, continue_from=continue_from)
        return trace

    def execute_turn(self, text, *, mode, run_id=None, stream=None, continue_from=None):
        """Execute one submitted turn with the mode chosen at submission."""
        if mode == 'chat':
            if continue_from is not None:
                raise ValueError('文档续写需要工作模式')
            return self.send_chat(text, run_id=run_id, stream=stream)
        if mode != 'work':
            raise ValueError('未知消息模式')
        return self.send_message(text, run_id=run_id, continue_from=continue_from)

    def send_message(self, text, *, run_id=None, continue_from=None):
        """保存输入、检索历史、运行Agent，返回结构化TurnResult。

        空输入、未打开会话或重复提交会抛异常；执行阶段错误记录到Trace，
        返回error/interrupted状态。检查点沿用Agent协议，失败不自动重放工具。
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("输入不能为空")
        selected = self.current_document()
        if continue_from and not selected:
            raise ValueError('请先选中原文档。')
        if selected:
            return self.send_document(selected['path'], text, mode=selected['mode'], run_id=run_id,
                                      continue_from=continue_from)
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("任务进行中，请等待完成")
        try:
            if self.session is None:
                raise ValueError("请先打开会话")
            session = self.session
            trace = self._start_turn(text.strip(), run_id=run_id)
            try:
                messages = session.messages + [{"role": "user", "content": text.strip()}]
                trace.record("run_start", user_input=text.strip(), session_id=session.session_id,
                             max_model_calls=self.task_policy.max_model_calls)
                trace.record("history_checkpoint", messages=messages)
                hits = search_memory(text, root=session.root, exclude_run=trace.run_id)
                registry = {name: dict(tool) for name, tool in (self.tool_registry or TOOLS).items()}
                archive = ContextArchive(session.directory)
                # 现代路径的查询与归档同步；旧字节回放不增加辅助声明。
                policy = self.context_policy or DEFAULT_POLICY
                history_enabled = policy.token_mode or policy.recovery_enabled
                if history_enabled:
                    registry['search_context_history'] = {'definition': SEARCH_HISTORY_TOOL, 'handler': archive.search, 'bounded': True}
                    registry['read_context_history'] = {'definition': READ_HISTORY_TOOL, 'handler': archive.read, 'bounded': True}
                def archive_context(history, definitions):
                    profile = current_profile()
                    receipt = archive.create(history, definitions, {'provider': profile.provider, 'model': profile.model,
                                                                    'tokenizer': profile.tokenizer})
                    trace.record('context_archived', **receipt)
                    return receipt
                if self.review_reports:
                    registry = {name: dict(tool) for name, tool in (registry or TOOLS).items()}
                    registry["save_report"]["handler"] = partial(registry["save_report"]["handler"], reviewer=ReportReviewer(trace, task=text.strip()))
                with model_scope(self.model_profile):
                    answer = run_turn(messages, trace, retrieved_hits=hits, context_policy=self.context_policy, task_policy=self.task_policy,
                                      protected_context=session.state.get('task_context'),
                                      archive_context=archive_context if history_enabled else None,
                                      **({"tool_registry": registry} if registry is not None else {}))
                result = TurnResult(answer, trace.last_status or "unknown", session.session_id,
                                  trace.run_id, trace.path, observer_errors=tuple(trace.observer_errors))
            except (Exception, KeyboardInterrupt) as exc:
                status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
                trace.record("run_end", status=status, error_type=type(exc).__name__)
                result = TurnResult("本轮已停止，请核对日志和最后完整检查点。", status,
                                  session.session_id, trace.run_id, trace.path,
                                  type(exc).__name__, tuple(trace.observer_errors))
            conversation.finish_turn(session, result)
            return result
        finally:
            self._lock.release()

    def send_chat(self, question, *, run_id=None, stream=None):
        """Chat uses only this session's visible text; the selected document remains bound for work."""
        if not isinstance(question, str) or not question.strip():
            raise ValueError('请输入问题')
        question = question.strip()
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('任务进行中，请等待完成')
        try:
            if self.session is None:
                raise ValueError('请先打开会话')
            trace = self._start_turn(question, run_id=run_id, mode='chat')
            trace.record('run_start', user_input=question, session_id=self.session.session_id, mode='chat')
            stream = stream or ChatStream()
            error_type = None
            try:
                with model_scope(self.model_profile):
                    policy = self.context_policy or DEFAULT_POLICY
                    messages = chat_messages(self.conversation_history(self.session), trace.run_id, policy,
                                             web_search=stream.web_search, directory=self.session.directory)
                    status = asyncio.run(stream.receive(messages, policy.output_tokens))
                answer = stream.text
            except KeyboardInterrupt:
                answer, status = stream.text, 'stopped'
            except Exception as exc:
                error_type = type(exc).__name__
                detail = str(exc) if isinstance(exc, ValueError) else '请检查连接和模型配置。'
                answer, status = stream.text or '聊天生成失败：' + detail, 'error'
            if answer and status in ('completed', 'stopped', 'truncated'):
                trace.record('history_checkpoint', messages=self.session.messages + [
                    {'role': 'user', 'content': question}, {'role': 'assistant', 'content': answer}])
            trace.record('final_answer', content=answer)
            trace.record('run_end', status=status, error_type=error_type)
            result = TurnResult(answer, status, self.session.session_id, trace.run_id, trace.path,
                                error_type, tuple(trace.observer_errors))
            conversation.finish_turn(self.session, result, chat_metadata=stream.metadata)
            return result
        finally:
            self._lock.release()

    def current_document(self):
        if self.session is None:
            raise ValueError('请先打开会话')
        return dict(self.session.state.get('active_document') or {})

    def select_document(self, path=None, *, mode='text'):
        """只选定文件；首次提问时才上传。空路径退出文档模式。"""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('任务进行中，不能切换文档')
        try:
            if self.session is None:
                raise ValueError('请先打开会话')
            selected = None
            if path is not None:
                from .document_service import TEXT, DOCUMENT
                target = Path(path).expanduser().resolve(strict=True)
                if mode not in ('text', 'rich') or not target.is_file() or target.suffix.lower() not in TEXT | DOCUMENT:
                    raise ValueError('文件类型或阅读模式不支持')
                selected = {'path': str(target), 'mode': mode}
            previous = self.session.state.get('active_document')
            self.session.state['active_document'] = selected
            try:
                self.session.save()
            except Exception:
                self.session.state['active_document'] = previous
                raise
            return dict(selected or {})
        finally:
            self._lock.release()

    def documents(self, *, session_id=None):
        from ..storage.document_registry import DocumentRegistry
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('任务进行中，请等待完成')
        try:
            session = self.read_session(session_id) if session_id else self.session
            if session is None:
                raise ValueError('请先打开会话')
            records = DocumentRegistry(session.directory).records
            return [{k: v for k, v in record.items() if k in
                     ('path', 'filename', 'purpose', 'status', 'expires_at', 'file_id', 'sha256')}
                    for record in records.values()]
        finally:
            self._lock.release()

    def send_document(self, path, question, *, mode='text', backend=None, new_conversation=False, retry_upload=False, run_id=None, continue_from=None):
        """同一文件与解析方式延续文档对话；每次仅附带一次文件。"""
        from .document_service import ask_document, previous_document_error
        from ..models.deepseek_files import DeepSeekFiles
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('任务进行中，请等待完成')
        try:
            if self.session is None:
                raise ValueError('请先打开会话')
            trace = self._start_turn(question, {'path': str(Path(path).expanduser().resolve()), 'mode': mode}, run_id, continue_from=continue_from)
            explanation = None
            if not new_conversation and not retry_upload and not continue_from:
                explanation = previous_document_error(self.conversation_history(self.session), trace.run_id, question)
            trace.record('run_start', user_input=question, session_id=self.session.session_id,
                         mode='document_status' if explanation else 'cloud_document')
            if explanation:
                trace.record('final_answer', content=explanation)
                trace.record('run_end', status='completed')
                result = TurnResult(explanation, 'completed', self.session.session_id, trace.run_id, trace.path,
                                    document_issue='status_explained')
                conversation.finish_turn(self.session, result)
                return result
            try:
                profile = self.model_profile or current_profile()
                result = ask_document(self.session.directory, backend or DeepSeekFiles(profile), path, question,
                                      mode=mode, max_output_tokens=(self.context_policy or DEFAULT_POLICY).output_tokens,
                                      new_conversation=new_conversation, retry_upload=retry_upload, run_id=trace.run_id,
                                      continue_from=continue_from)
                self.session.state['active_document'] = {'path': result['document']['path'], 'mode': mode}
                trace.record('document_answer', **result)
                trace.record('document_usage', usage=result.get('usage'), budget=result['budget'])
                record = result['document']
                answer = result['answer'] + '\n\n参考文件：' + record['filename'] + '（位置为模型提供，请对照原文核对）'
                messages = self.session.messages + [
                    {'role': 'user', 'content': '[云端文档问答] ' + record['filename'] + '\n' + question},
                    {'role': 'assistant', 'content': answer}]
                trace.record('history_checkpoint', messages=messages)
                trace.record('final_answer', content=answer)
                truncated = result.get('finish_reason') == 'length'
                status = 'truncated' if truncated else 'completed'
                trace.record('run_end', status=status)
                result = TurnResult(answer, status, self.session.session_id, trace.run_id, trace.path,
                                    document_issue='output_limit' if truncated else None)
            except (Exception, KeyboardInterrupt) as exc:
                status = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'error'
                trace.record('run_end', status=status, error_type=type(exc).__name__)
                from .document_service import document_error
                from ..models.deepseek_files import IncompleteDocumentResponse
                issue = None
                detail = document_error(exc)
                if isinstance(exc, IncompleteDocumentResponse):
                    trace.record('document_incomplete', finish_reason=exc.finish_reason, usage=exc.usage)
                    if exc.finish_reason == 'length':
                        issue = 'output_limit'
                        limit = (self.context_policy or DEFAULT_POLICY).output_tokens
                        detail = (f'模型生成的回答达到本轮输出上限（{limit:,} token），完整答案未保存。'
                                  '可以重新生成简短版，或指定一节分开总结。')
                result = TurnResult('文档问答停止：' + detail, status, self.session.session_id,
                                  trace.run_id, trace.path, type(exc).__name__, document_issue=issue)
            conversation.finish_turn(self.session, result)
            return result
        finally:
            self._lock.release()

    def close(self):
        """释放当前会话的文件锁；运行过程中拒绝关闭。"""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("任务进行中，不能关闭会话")
        try:
            if self.session:
                self.session.close()
                self.session = None
        finally:
            self._lock.release()
