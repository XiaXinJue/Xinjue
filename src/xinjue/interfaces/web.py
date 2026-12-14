"""Same-origin local browser app. Run with python -m src.xinjue.interfaces.web."""
import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi import Response
from ..application import media
from ..models.profile import current_profile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..application.scheduler import TaskScheduler
from ..application.coding_delivery import repair_report
from ..application.service import AgentService
from ..application.semantic_index import load_retriever
from ..application.session_queries import MissingReceipt, SourceVersionChanged, read_source, report_path, session_detail
from ..paths import PROJECT_ROOT
from .model_options import add_model_arguments, check_startup_tokenizer, model_settings


class DocumentQuestion(BaseModel):
    path: str = Field(min_length=1)
    mode: Literal['text', 'rich'] = 'text'
    new_conversation: bool = False
    retry_upload: bool = False


class Question(BaseModel):
    image_id: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    web_search: bool = False
    thinking: bool = False
    document: DocumentQuestion | None = None
    text: str = Field(min_length=1, max_length=32000)
    mode: Literal["chat", "work"] | None = None
    continue_from: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class TaskRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=12000)
    mode: Literal["auto", "library", "coding", "integrated", "review"] = "auto"
    library: str | None = None
    repo: str | None = None
    edit: bool = False
    generate: bool = True


class TaskAction(BaseModel):
    rule: str | None = None
    answer: str | None = Field(default=None, max_length=4000)


class Title(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class Document(BaseModel):
    path: str | None = None
    mode: Literal['text', 'rich'] = 'text'


def create_app(service, assets=None, *, max_workers=2, coding_task_root=None, integrated_root=None):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock
    pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="integrated")
    active = {}
    mutex = Lock()
    scheduler = TaskScheduler(service, max_workers)
    coding_root = coding_task_root or Path.home() / ".xinjue" / "coding-tasks"

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await asyncio.to_thread(pool.shutdown)
            await asyncio.to_thread(scheduler.close)
            service.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', '[::1]'])

    @app.middleware('http')
    async def local_actions(request: Request, call_next):
        if request.url.path.startswith("/api/integrated") and request.client and request.client.host not in (
                "127.0.0.1", "::1", "testclient"):
            return JSONResponse({"detail": "本机任务仅支持本地访问"}, status_code=403)
        if request.method == 'POST' and request.headers.get('x-xinjue-action') != 'local':
            return JSONResponse({'detail': '请从本机工作台发起操作'}, status_code=403)
        return await call_next(request)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=400)

    @app.exception_handler(MissingReceipt)
    async def missing_receipt(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=404)

    @app.exception_handler(SourceVersionChanged)
    async def version_changed(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    def idle(sid):
        if scheduler.session_jobs(sid):
            raise HTTPException(409, '当前任务正在进行')

    def read_view(sid):
        return session_detail(service.read_session(sid), scheduler.session_jobs(sid))

    from ..application import orchestrator

    task_root = integrated_root or orchestrator.ROOT

    @app.post("/api/integrated")
    def create_task(body: TaskRequest):
        try:
            return orchestrator.intake(body.goal, body.mode, body.library or None,
                                       body.repo or None, body.edit, task_root, generate=body.generate)
        except OSError as error:
            raise HTTPException(400, str(error))

    def execute(task_id, answer, resume):
        from ..models.profile import model_scope
        with model_scope(service.model_profile):
            orchestrator.run(task_root, task_id, answer=answer, resume=resume)

    @app.get('/api/integrated/{task_id}')
    @app.post('/api/integrated/{task_id}/stop')
    def integrated(task_id: str, request: Request):
        try:
            result = orchestrator.status(task_root, task_id, request.method == "POST")
            with mutex:
                future = active.get(task_id)
                if future and future.done():
                    active.pop(task_id)
                    result = orchestrator.status(task_root, task_id)
                    if future.exception():
                        result["error"] = str(future.exception())
                elif future:
                    result["running"] = True
            return result
        except FileNotFoundError:
            raise HTTPException(404, "综合任务或关联文件不存在")

    @app.post("/api/integrated/{task_id}/{action}")
    def start_task(task_id: str, action: Literal["run", "resume", "answer"], body: TaskAction):
        try:
            _, task = orchestrator.load(task_root, task_id)
        except FileNotFoundError:
            raise HTTPException(404, "找不到任务")
        answer = None
        if action == "answer":
            if body.rule not in task.get("questions", {}) or not (body.answer or "").strip():
                raise ValueError("请回答待澄清规则")
            answer = (body.rule, body.answer)
        with mutex:
            if task_id in active and not active[task_id].done():
                raise HTTPException(409, "任务正在执行")
            active[task_id] = pool.submit(execute, task_id, answer, action == "resume")
        return dict(task, running=True)

    @app.get('/api/coding/{task_id}')
    def coding_status(task_id: str, repair_id: str | None = None, diff: bool = False):
        return repair_report(task_id, coding_root, repair_id=repair_id, include_diff=diff)

    @app.post('/api/coding/{task_id}/stop')
    def coding_stop(task_id: str):
        return repair_report(task_id, coding_root, stop=True)

    @app.get('/api/sessions')
    async def sessions():
        return service.sessions()

    @app.get('/api/trash')
    async def trash_list():
        return service.sessions(trashed=True)

    @app.post('/api/sessions/{sid}/rename')
    async def rename(sid: str, body: Title):
        idle(sid)
        service.manage_session(sid, "rename", title=body.title)
        return {"ok": True}

    @app.post('/api/sessions/{sid}/trash')
    async def trash(sid: str):
        idle(sid)
        service.manage_session(sid, "trash")
        return {"ok": True}

    @app.post('/api/sessions/{sid}/restore')
    async def restore(sid: str):
        idle(sid)
        service.manage_session(sid, "restore")
        return {"ok": True}

    @app.post('/api/sessions')
    async def new_session():
        sid = service.open_session().session_id
        service.close()
        return read_view(sid)

    @app.get('/api/sessions/{sid}')
    async def session_view(sid: str):
        return read_view(sid)

    @app.post('/api/sessions/{sid}/document')
    async def document(sid: str, body: Document):
        idle(sid)
        service.open_session(sid)
        try:
            service.select_document(body.path, mode=body.mode)
        except OSError:
            raise HTTPException(400, '文件不存在或无法访问')
        finally:
            service.close()
        return read_view(sid)

    @app.get('/api/sessions/{sid}/documents')
    async def documents(sid: str):
        current = service.read_session(sid).state.get('active_document') or {}
        return {'current': current, 'documents': service.documents(session_id=sid)}

    @app.get('/api/sessions/{sid}/memory')
    async def memory(sid: str):
        directory = service.read_session(sid).directory
        return {'text': (directory / 'SESSION.md').read_text(encoding='utf-8')}

    @app.get('/api/search')
    async def search(q: str):
        return service.search(q)

    @app.post('/api/sessions/{sid}/messages', status_code=202)
    async def submit(sid: str, body: Question):
        return scheduler.submit(sid, body.text, body.mode, body.continue_from,
                                image_id=body.image_id, web_search=body.web_search, thinking=body.thinking,
                                document=body.document.model_dump() if body.document else None)

    async def limited_body(request, limit):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413, '文件过大')
            data.extend(chunk)
        return bytes(data)

    @app.post('/api/sessions/{sid}/images')
    async def upload_image(sid: str, request: Request):
        directory = service.read_session(sid).directory
        raw = await limited_body(request, 8 * 1024 * 1024)
        return {'id': await asyncio.to_thread(media.save_image, directory, raw)}

    @app.get('/api/sessions/{sid}/images/{key}')
    async def image(sid: str, key: str):
        return FileResponse(media.image_path(service.read_session(sid).directory, key), media_type='image/jpeg')

    @app.post('/api/transcribe')
    async def transcribe(request: Request):
        raw = await limited_body(request, 8 * 1024 * 1024)
        if raw[:4] != b'RIFF' or raw[8:12] != b'WAVE':
            raise ValueError('录音应为 WAV 格式')
        result = await media.speech_request(service.model_profile or current_profile(), 'asr',
                                           files={'file': ('voice.wav', raw, 'audio/wav')})
        text = result.json().get('text')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('没有识别到语音')
        return {'text': text}

    @app.post('/api/sessions/{sid}/speech/{turn}')
    async def speak(sid: str, turn: str, part: int = 0):
        row = next((r for r in service.conversation_history(service.read_session(sid))
                    if r['role'] == 'assistant' and r.get('turn_id') == turn), None)
        parts = media.speech_parts(row['text']) if row else []
        if not 0 <= part < len(parts):
            raise HTTPException(404, '未找到可朗读的回答')
        result = await media.speech_request(service.model_profile or current_profile(), 'tts',
                                           json={'text': parts[part], 'format': 'wav', 'filter_markdown': True})
        return Response(result.content, media_type='audio/wav', headers={'X-Speech-Parts': str(len(parts))})

    @app.get('/api/jobs/{jid}')
    async def job_view(jid: str):
        state = scheduler.get(jid)
        if not state:
            raise HTTPException(404, '任务进度已过期，可在会话历史中核对结果')
        return state

    @app.post('/api/jobs/{jid}/stop')
    async def stop(jid: str):
        try:
            return scheduler.stop_chat(jid)
        except KeyError:
            raise HTTPException(404, '未找到该任务')
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.get('/api/jobs/{jid}/events')
    async def events(jid: str):
        state = await job_view(jid)
        async def changes():
            last = None
            current = state
            while current:
                if current != last:
                    yield 'data: ' + json.dumps(current, ensure_ascii=False) + '\n\n'
                    last = current
                if current['done']:
                    break
                await asyncio.sleep(0.15)
                current = scheduler.get(jid)
        return StreamingResponse(changes(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-store'})

    @app.get('/api/sessions/{sid}/source')
    async def source(sid: str, item: int, turn: str | None = None, message: int | None = None):
        text = read_source(service.read_session(sid), item, turn=turn, message=message)
        return {'text': text}

    @app.get('/api/sessions/{sid}/reports/{name}')
    async def report(sid: str, name: str, turn: str | None = None, message: int | None = None):
        path = report_path(service.read_session(sid), name, turn=turn, message=message)
        return FileResponse(path, filename=name, media_type='text/markdown')

    if assets:
        app.mount('/', StaticFiles(directory=assets, html=True))
    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description='Xinjue 本机浏览器工作台')
    parser.add_argument('--data-root', type=Path, default=PROJECT_ROOT / 'data')
    parser.add_argument('--library-root', type=Path)
    parser.add_argument('--integrated-root', type=Path, help='与 task --root 对应')
    parser.add_argument('--coding-task-root', type=Path, help='编码任务目录，与 CLI 的 --task-root 对应')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--host', default='127.0.0.1', help='监听地址；本机默认回环，容器使用 0.0.0.0')
    parser.add_argument('--max-workers', type=int, default=2, help='同时执行的会话数（默认 2）')
    parser.add_argument('--hybrid-index', type=Path, help='启用本地 1∶1 混合检索的已有索引')
    add_model_arguments(parser)
    args = parser.parse_args()
    try:
        profile, policy, task = model_settings(args)
    except ValueError as exc:
        parser.error(str(exc))
    if args.max_workers < 1:
        parser.error('--max-workers 必须为正整数')
    check_startup_tokenizer(parser, profile, policy)
    assets = PROJECT_ROOT / 'web/dist'
    if not (assets / 'index.html').is_file():
        parser.error('请先在 web 目录运行 npm ci 和 npm run build')
    retriever = None
    if args.hybrid_index:
        if not args.library_root:
            parser.error('启用混合检索时请指定 --library-root')
        from ..models.local_embeddings import LocalBGE
        retriever = load_retriever(args.library_root, args.hybrid_index, embedder=LocalBGE(), hybrid=True)
    service = AgentService(data_root=args.data_root, library_root=args.library_root, document_retriever=retriever,
                           model_profile=profile, context_policy=policy, task_policy=task)
    uvicorn.run(create_app(service, assets, max_workers=args.max_workers, coding_task_root=args.coding_task_root, integrated_root=args.integrated_root),
                host=args.host, port=args.port)


if __name__ == '__main__':
    main()
