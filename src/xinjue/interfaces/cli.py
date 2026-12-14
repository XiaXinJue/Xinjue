"""终端适配器：只解析命令和显示事件，业务流程交给AgentService。"""
from .history import show_history
import argparse
import json
import os
import sys

from ..application.document_service import CONTINUE_DOCUMENT
from ..application.chat import ChatStream
from ..application.service import AgentService
from .model_options import add_model_arguments, check_startup_tokenizer, model_settings
from ..paths import PROJECT_ROOT
from ..application.semantic_index import save_index, load_retriever
from .context_status import ContextStatus


def show_session(session):
    """显示会话ID、说明位置与未完成任务的恢复提示。"""
    print(f"[会话] {session.session_id}")
    print(f"[说明文档] {session.notes_path}")
    if session.status not in ("new", "completed", "stopped", "truncated"):
        print("[恢复提示] 上次运行未正常完成，请核对日志中的工具动作；不会自动重放。")


def show_event(entry):
    """将核心事件转成终端进度；其他界面可以提供自己的事件回调。"""
    event, data = entry["event"], entry["data"]
    if event == "run_start":
        if data.get("mode") != "chat":
            print(f"[运行记录] {entry['run_id']}")
    elif event == "tool_call":
        print(f"[工具调用] {data['name']} 参数={data['arguments']}")
    elif event == "tool_result":
        print(f"[工具结果] {json.dumps(data['result'], ensure_ascii=False)}")
    elif event == "context_compression_end":
        print(f"[上下文压缩] {data['status']}")
    elif event == 'document_usage':
        usage = data.get('usage') or {}
        print('[文档用量] 实际输入=' + str(usage.get('prompt_tokens', '未知')) +
              '，实际输出=' + str(usage.get('completion_tokens', '未知')) +
              '，历史轮数=' + str(data['budget']['prior_turns']))
    elif event == "memory_retrieval":
        print(f"[历史检索] 本次采用 {data['selected_count']} 条")


def main(argv=None, *, session_root=None, runs_root=None, output_root=None):
    """启动终端界面；argv用于测试/嵌入，session_root用于隔离评估数据。"""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['task']:
        from .task_cli import main as task
        return task(argv[1:])
    if argv[:1] == ['coding']:
        from .coding_cli import main as coding
        return coding(argv[1:])
    if argv[:1] == ['connect']:
        from .connected_cli import main as connected
        return connected(argv[1:])
    parser = argparse.ArgumentParser(description="Xinjue：本地会话保存与恢复",
        epilog="使用 connect --help 查看连接工作台的用法，coding --help 查看编码任务工作区。")
    parser.add_argument('--mode', choices=('chat', 'work'), help='当前对话模式')
    parser.add_argument("--data-root", help="统一数据目录，默认项目 data；每会话独立日志与报告")
    parser.add_argument("--session", help="恢复指定会话ID")
    parser.add_argument("--list-sessions", action="store_true", help="列出已保存会话")
    parser.add_argument("--library-root", help="只读文本资料目录，默认 workspace")
    parser.add_argument("--output-root", help="报告输出目录，默认当前会话 outputs；显式指定时共用该目录")
    add_model_arguments(parser)
    parser.add_argument('--retrieval', choices=('keyword','cloud-embedding','local-bge','hybrid-local'), default='keyword', help='关键词、云端向量或本地BGE-M3检索；hybrid-local等权融合BM25和本地向量')
    parser.add_argument('--semantic-index', help='资料目录外的语义索引JSON路径')
    parser.add_argument('--build-semantic-index', action='store_true', help='使用所选embedding后端建索引；local-bge本地计算，cloud-embedding发送云端')
    parser.add_argument('--import-document', help='使用云端OCR导入PDF/Office到library-root；需semantic-index，可能计费，完成后退出')
    parser.add_argument('--web-search', action='store_true', help='聊天时允许 DeepSeek 联网搜索和阅读链接')
    parser.add_argument('--thinking', action='store_true', help='聊天时开启 DeepSeek 深度思考')
    args = parser.parse_args(argv)
    try:
        profile, policy, task = model_settings(args)
    except ValueError as exc:
        parser.error(str(exc))
    grouped = session_root is None and runs_root is None
    if args.data_root and not grouped:
        parser.error("评估/嵌入目录已指定，不能同时使用 --data-root")
    if args.import_document:
        if not args.library_root or not args.semantic_index:
            parser.error('导入需要 --library-root 转换文本目录和 --semantic-index 索引路径')
        from ..application.document_import import import_document
        from ..models.document_ocr import DeepSeekOCR
        ocr = DeepSeekOCR(profile)
        try:
            print(json.dumps(import_document(args.import_document,args.library_root,args.semantic_index,ocr=ocr),ensure_ascii=False))
        finally:
            ocr.close()
        return
    retriever = None
    if args.build_semantic_index or args.retrieval in ('cloud-embedding','local-bge','hybrid-local'):
        if not args.library_root or not args.semantic_index:
            parser.error('云端检索需要显式指定 --library-root 和 --semantic-index')
        try:
            embedder = None
            if args.retrieval in ('local-bge','hybrid-local'):
                from ..models.local_embeddings import LocalBGE
                embedder = LocalBGE()
            if args.build_semantic_index:
                print(json.dumps(save_index(args.library_root,args.semantic_index,embedder=embedder),ensure_ascii=False))
                return
            retriever=load_retriever(args.library_root,args.semantic_index,embedder=embedder,hybrid=args.retrieval=='hybrid-local')
        except ValueError as exc:
            parser.error(str(exc))
        except OSError:
            parser.error('语义索引读写失败，请检查目录权限和磁盘空间')
    if not args.list_sessions:
        check_startup_tokenizer(parser, profile, policy)
    service = AgentService(session_root=session_root, on_event=ContextStatus(show_event), runs_root=runs_root,
                           library_root=args.library_root, output_root=args.output_root or output_root,
                           context_policy=policy, task_policy=task,
                           model_profile=profile,
                           document_retriever=retriever,
                           data_root=(args.data_root or PROJECT_ROOT / "data") if grouped else None,
                           legacy_root=PROJECT_ROOT / "sessions" if grouped and args.data_root is None else None)
    if args.list_sessions:
        print(json.dumps(service.sessions(), ensure_ascii=False, indent=2))
        return
    try:
        try:
            service.open_session(args.session)
            mode = args.mode or (service.preferred_mode() if grouped else "work")
            show_session(service.session_info())
            print("[保存路径] " + json.dumps(service.storage_paths(), ensure_ascii=False))
        except (ValueError, OSError) as exc:
            print(f"无法打开会话：{exc}")
            return
        print("命令：/chat /work /continue /exit /new /sessions /rename 新标题 /trash /bin /restore 会话ID /resume 会话ID /history /memory /search 关键词 /document /document-new /document-retry /document-select /document-off /documents")
        while True:
            try:
                current = service.current_document()
                prompt = '你[聊天]：' if mode == 'chat' else ('你[文档 ' + os.path.basename(current['path']) + ']：' if current else '你[工作]：')
                text = input(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if text == "/exit":
                break
            if not text:
                continue
            try:
                if text in ('/chat', '/work'):
                    mode = text[1:]
                elif text == '/documents':
                    print(json.dumps({'current': service.current_document(), 'documents': service.documents()}, ensure_ascii=False, indent=2))
                elif text == '/document-off':
                    service.select_document()
                    print('已解除文档绑定。')
                elif text == '/document-select':
                    path = input('文件路径（首次提问时上传云端）：').strip().strip('"')
                    reading_mode = input('阅读方式 text / rich [text]：').strip() or 'text'
                    service.select_document(path, mode=reading_mode)
                    mode = 'work'
                    print('已选定文档，直接输入问题即可；/document-off 退出。')
                elif text in ("/document", "/document-new", "/document-retry"):
                    path = input("文件路径（上传到 DeepSeek，解析及对话可能计费）：").strip().strip('"')
                    reading_mode = input("阅读方式 text=文字 / rich=图文 [text]：").strip() or 'text'
                    question = input("文档问题（同一文件延续对话；/document-new 开始新对话）：").strip()
                    print('[预算] 云端文件展开 token 数未知；单文件请求，以实际 usage 为准。')
                    retry = text == '/document-retry'
                    if retry and input('上次上传可能已成功并计费。确认再次上传请输入 RETRY：').strip() != 'RETRY':
                        print('已取消再次上传。')
                        continue
                    mode = 'work'
                    result = service.send_document(path, question, mode=reading_mode,
                        new_conversation=text == '/document-new', retry_upload=retry)
                    print(f"[运行状态] {result.status}；日志：{result.trace_path}")
                    print(f"Xinjue：{result.answer}")
                elif text.startswith("/rename "):
                    service.manage_session(service.session_info().session_id, "rename", title=text[8:])
                    print("会话已重命名")
                elif text == "/trash":
                    service.manage_session(service.session_info().session_id, "trash")
                    print("已移入回收站，使用 /bin 查看")
                    service.open_session()
                    mode = args.mode or (service.preferred_mode() if grouped else "work")
                    show_session(service.session_info())
                elif text == "/bin":
                    print(json.dumps(service.sessions(trashed=True), ensure_ascii=False, indent=2))
                elif text.startswith("/restore "):
                    service.manage_session(text[9:].strip(), "restore")
                    print("会话已恢复，可用 /resume 打开")
                elif text == "/sessions":
                    print(json.dumps(service.sessions(), ensure_ascii=False, indent=2))
                elif text == "/history":
                    rows = service.conversation_history(service.session)
                    show_history(rows)
                elif text == "/memory":
                    print(service.notes())
                elif text.startswith("/search "):
                    print(json.dumps(service.search(text[8:]), ensure_ascii=False, indent=2))
                elif text == "/new" or text.startswith("/resume "):
                    service.open_session(None if text == "/new" else text[8:].strip())
                    mode = args.mode or (service.preferred_mode() if grouped else "work")
                    show_session(service.session_info())
                    print("[保存路径] " + json.dumps(service.storage_paths(), ensure_ascii=False))
                elif text == '/continue':
                    source = service.continuation_turn()
                    if mode != 'work' or not source:
                        raise ValueError('请在工作模式选择有未完回答的文档。')
                    result = service.execute_turn(CONTINUE_DOCUMENT, mode=mode, continue_from=source)
                    print(f"Xinjue：{result.answer}")
                    print(f"[运行状态] {result.status}；日志：{result.trace_path}")
                elif text.startswith("/"):
                    print("未知命令。可用：/exit /new /sessions /rename 新标题 /trash /bin /restore 会话ID /resume 会话ID /history /memory /search 关键词")
                else:
                    stream = None
                    if mode == 'chat':
                        stream = ChatStream(web_search=args.web_search, thinking=args.thinking, on_text=lambda delta: print(delta, end='', flush=True))
                        print("Xinjue：", end='', flush=True)
                    result = service.execute_turn(text, mode=mode, stream=stream)
                    if stream is not None:
                        print('' if stream.text else result.answer)
                    else:
                        print(f"Xinjue：{result.answer}")
                    print(f"[运行状态] {result.status}；日志：{result.trace_path}")
                    if result.error_type:
                        print(f"[错误类型] {result.error_type}")
                    if result.observer_errors:
                        print("[显示提示] 部分事件显示失败，请以日志为准。")
            except (ValueError, OSError, RuntimeError) as exc:
                print(f"操作失败：{exc}")
    finally:
        service.close()
