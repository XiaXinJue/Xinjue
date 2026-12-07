"""Bounded execution across sessions and FIFO turns inside a session."""
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Condition
from uuid import uuid4

from .document_service import CONTINUE_DOCUMENT
from .chat import ChatStream
from .service import AgentService
from ..storage.conversation import recover_turn


@dataclass
class Job:
    session_id: str
    question: str
    mode: str
    stream: ChatStream | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    continue_from: str | None = None
    document: dict | None = None
    status: str = 'queued'
    stage: str = '排队中'
    error: str = ''

    def view(self):
        return {'id': self.id, 'session_id': self.session_id, 'status': self.status,
                'mode': self.mode, 'partial': self.stream.text if self.stream else '',
                'stage': self.stream.stage if self.stream and self.status == 'running' and self.stage == '正在生成回答' else self.stage, 'done': self.status not in ('queued', 'running'), 'error': self.error}


@dataclass
class SessionQueue:
    worker: AgentService
    jobs: deque = field(default_factory=deque)


class TaskScheduler:
    def __init__(self, service, max_workers=2):
        self.service = service
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='xinjue-turn')
        self.condition = Condition()
        self.sessions = {}
        self.active = {}
        self.finished = OrderedDict()
        self.closing = False

    def submit(self, sid, question, mode=None, continue_from=None, *, document=None, image_id=None, web_search=False, thinking=False):
        question = question.strip()
        if not question:
            raise ValueError('请输入问题')
        if mode not in (None, 'chat', 'work'):
            raise ValueError('未知消息模式')
        with self.condition:
            if self.closing:
                raise ValueError('服务正在关闭')
            queue = self.sessions.get(sid)
            if queue is None:
                queue = SessionQueue(self.service.session_worker(sid))
            try:
                selected = mode or queue.worker.preferred_mode()
                if (web_search or thinking) and selected != 'chat':
                    raise ValueError('联网和深度思考选项仅用于聊天模式')
                if image_id:
                    from .media import image_path
                    if selected != 'chat':
                        raise ValueError('请在聊天模式发送图片')
                    image_path(queue.worker.session.directory, image_id)
                if document is not None and (selected != 'work' or continue_from is not None):
                    raise ValueError('显式文档问题需要工作模式')
                if continue_from is not None:
                    if selected != 'work' or queue.jobs or queue.worker.continuation_turn() != continue_from:
                        raise ValueError('待续写回答已变化或会话正忙，请刷新后再试。')
                    question = CONTINUE_DOCUMENT
                job = Job(sid, question, selected, ChatStream(web_search=web_search, thinking=thinking) if selected == 'chat' else None,
                          continue_from=continue_from, document=document)
                source = {'path': document['path'], 'mode': document['mode']} if document else None
                queue.worker.enqueue_question(job.id, question, selected, continue_from, document=source, image_id=image_id)
            except BaseException:
                if not queue.jobs:
                    queue.worker.close()
                raise
            self.sessions[sid] = queue
            self.active[job.id] = job
            queue.jobs.append(job)
            if len(queue.jobs) == 1:
                self.pool.submit(self._execute, queue, job)
            return job.view()

    def session_jobs(self, sid):
        with self.condition:
            queue = self.sessions.get(sid)
            return [job.view() for job in queue.jobs] if queue else []

    def get(self, jid):
        with self.condition:
            job = self.active.get(jid) or self.finished.get(jid)
            return job.view() if job else None

    def stop_chat(self, jid):
        with self.condition:
            job = self.active.get(jid) or self.finished.get(jid)
            if not job:
                raise KeyError(jid)
            if job.mode != 'chat':
                raise ValueError('只能停止聊天生成')
            if job.status == 'queued':
                raise ValueError('聊天仍在排队，开始生成后可停止')
            if job.status == 'running' and job.stream.stop():
                job.stage = '正在停止'
            return job.view()

    def _execute(self, queue, job):
        stages = {'list_files': '正在查看资料目录', 'search_documents': '正在检索资料',
                  'read_file': '正在核对原文', 'read_document': '正在核对原文', 'save_report': '正在准备报告'}

        def observe(entry):
            stage = None
            if entry['event'] == 'tool_call':
                stage = stages.get(entry['data']['name'], '正在整理依据')
            elif entry['event'] == 'report_review_request':
                stage = '正在复核报告'
            if stage:
                with self.condition:
                    job.stage = stage

        with self.condition:
            job.status = 'running'
            job.stage = '正在生成回答' if job.mode == 'chat' else '正在准备回答'
        worker = queue.worker
        status, error = 'error', ''
        try:
            worker.on_event = observe
            if job.document:
                result = worker.send_document(question=job.question, run_id=job.id, **job.document)
            else:
                result = worker.execute_turn(job.question, mode=job.mode, run_id=job.id,
                                             stream=job.stream, continue_from=job.continue_from)
            status = result.status
        except Exception as exc:
            error = f'任务未完整保存，请核对会话状态（{type(exc).__name__}）'
        finally:
            worker.on_event = None
            with self.condition:
                try:
                    if error:
                        recover_turn(worker.session, job.id)
                finally:
                    job.status, job.error = status, error
                    job.stage = '已完成' if status == 'completed' else '本轮已停止'
                    job.stream = None
                    job.question = ''
                    self.finished[job.id] = self.active.pop(job.id)
                    if len(self.finished) > 256:
                        self.finished.popitem(last=False)
                    queue.jobs.popleft()
                    if queue.jobs:
                        self.pool.submit(self._execute, queue, queue.jobs[0])
                    else:
                        del self.sessions[job.session_id]
                        worker.close()
                    self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closing = True
            self.condition.wait_for(lambda: not self.sessions)
        self.pool.shutdown(wait=True)
