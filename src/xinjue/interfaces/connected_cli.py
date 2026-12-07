"""Terminal client for the same local task queue used by the browser."""
from urllib.parse import urlencode
from .history import show_history
import argparse
from http.client import HTTPConnection, HTTPException
import json
from time import sleep
from uuid import UUID


class LocalClient:
    def __init__(self, port):
        self.port = port

    def request(self, path, body=None):
        connection = HTTPConnection('127.0.0.1', self.port, timeout=15)
        try:
            data = json.dumps(body).encode() if body is not None else None
            connection.request('POST' if data is not None else 'GET', '/api/' + path, body=data,
                               headers={'Content-Type': 'application/json', 'X-Xinjue-Action': 'local'})
            response = connection.getresponse()
            payload = json.loads(response.read())
            if response.status >= 400:
                raise ValueError(payload.get('detail', '工作台请求失败'))
            return payload
        finally:
            connection.close()

    def ask(self, sid, question, mode=None, *, document=None, web_search=False, thinking=False):
        path = 'sessions/' + sid
        payload = {'text': question, 'mode': mode}
        if mode == 'chat':
            payload.update(web_search=web_search, thinking=thinking)
        if document is not None:
            payload['document'] = document
        elif question == '/continue':
            source = self.request(path).get('continue_from')
            if mode != 'work' or not source:
                raise ValueError('请在工作模式选择有未完回答的文档。')
            payload['continue_from'] = source
        job = self.request(path + '/messages', payload)
        print(f"[任务] {job['id']}", flush=True)
        last = None
        shown = ''
        try:
            while not job['done']:
                if job['stage'] != last and not shown:
                    print(job['stage'], flush=True)
                    last = job['stage']
                partial = job.get('partial', '')
                if partial and partial != shown:
                    print(('' if shown else 'Xinjue：') + partial[len(shown):], end='', flush=True)
                    shown = partial
                sleep(0.15)
                job = self.request('jobs/' + job['id'])
        except KeyboardInterrupt:
            if job['mode'] != 'chat' or job['status'] != 'running':
                raise
            self.request('jobs/' + job['id'] + '/stop', {})
            while not job['done']:
                sleep(0.15)
                job = self.request('jobs/' + job['id'])
        for row in reversed(self.request(path)['messages']):
            if row['role'] == 'assistant' and row.get('turn_id') == job['id']:
                print(row['text'][len(shown):] if shown else 'Xinjue：' + row['text'])
                if job['status'] == 'stopped':
                    print('已停止')
                    return
                if job['status'] == 'truncated' and row.get('document_issue') == 'output_limit':
                    print('回答未完，输入 /continue 继续生成。')
                    return
                if job['status'] != 'completed':
                    raise ValueError(job['error'] or '任务已停止')
                return
        raise ValueError(job['error'] or '本轮未完整保存，请查看会话历史')


def session_id(value):
    try:
        return UUID(value).hex
    except ValueError:
        raise ValueError('请提供有效会话编号，可用 /sessions 或 /bin 查看。') from None


def main(argv):
    parser = argparse.ArgumentParser(description='连接本机 FastAPI 后端，共用网页的会话、资料和任务队列')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--session', type=lambda s: UUID(s).hex, help='接续会话编号，省略时新建')
    parser.add_argument('--ask', help='提交一个问题，等待回答后退出')
    parser.add_argument('--mode', choices=('chat', 'work'))
    parser.add_argument('--web-search', action='store_true', help='聊天时允许 DeepSeek 联网搜索和阅读链接')
    parser.add_argument('--thinking', action='store_true', help='聊天时开启 DeepSeek 深度思考')
    args = parser.parse_args(argv)
    client = LocalClient(args.port)
    try:
        view = client.request('sessions/' + args.session) if args.session else client.request('sessions', {})
        sid = view['id']
        mode = args.mode or view['mode']
        print('[会话] ' + sid)
        if args.ask is not None:
            client.ask(sid, args.ask, mode, web_search=args.web_search, thinking=args.thinking)
            return
        help_text = ('/sessions 列表，/new 新建，/resume ID 打开，/rename 标题，'
                     '/trash 移入回收站，/bin 回收站，/restore ID 恢复，'
                     '/chat，/work，/continue，/history，/memory，/search 关键词，/documents，'
                     '/document-select，/document-off，/document，/document-new，/document-retry，/exit')
        print(help_text)
        while True:
            text = input('你[聊天]：' if mode == 'chat' else '你[工作]：').strip()
            if not text:
                continue
            parts = text.split(maxsplit=1)
            command = parts[0]
            argument = parts[1] if len(parts) == 2 else ''
            try:
                if text == '/exit':
                    return
                if text in ('/chat', '/work'):
                    mode = text[1:]
                elif text in ('/sessions', '/bin'):
                    entries = client.request('sessions' if text == '/sessions' else 'trash')
                    for entry in entries:
                        marker = '*' if entry['session_id'] == sid else ' '
                        print(f"{marker} {entry['session_id']}  {entry['title'] or '未命名'}")
                    if not entries:
                        print('列表为空')
                elif text in ('/new', '/trash') or command == '/resume':
                    if text == '/trash':
                        client.request(f'sessions/{sid}/trash', {})
                        print('已移入回收站')
                    if command == '/resume':
                        view = client.request('sessions/' + session_id(argument))
                    else:
                        view = client.request('sessions', {})
                    sid, mode = view['id'], args.mode or view['mode']
                    print('[会话] ' + sid)
                elif command == '/rename':
                    if not argument:
                        raise ValueError('用法：/rename 新标题')
                    client.request(f'sessions/{sid}/rename', {'title': argument})
                    print('会话已重命名')
                elif command == '/restore':
                    client.request('sessions/' + session_id(argument) + '/restore', {})
                    print('会话已恢复，可用 /resume 打开')
                elif text == '/history':
                    show_history(client.request('sessions/' + sid)['messages'])
                elif text == '/memory':
                    print(client.request(f'sessions/{sid}/memory')['text'])
                elif command == '/search' and argument:
                    print(json.dumps(client.request('search?' + urlencode({'q': argument})), ensure_ascii=False, indent=2))
                elif text == '/documents':
                    print(json.dumps(client.request(f'sessions/{sid}/documents'), ensure_ascii=False, indent=2))
                elif text == '/document-off':
                    client.request(f'sessions/{sid}/document', {'path': None})
                    print('已解除文档绑定。')
                elif text in ('/document-select', '/document', '/document-new', '/document-retry'):
                    path = input('后端文件路径（Docker 示例 /library/notes.txt，首次提问时上传云端）：').strip().strip('"')
                    reading = input('阅读方式 text / rich [text]：').strip() or 'text'
                    if not path or reading not in ('text', 'rich'):
                        raise ValueError('请输入文件路径并选择 text 或 rich')
                    document = {'path': path, 'mode': reading}
                    if text == '/document-select':
                        client.request(f'sessions/{sid}/document', document)
                        mode = 'work'
                        print('已选定文档，直接输入问题即可；/document-off 退出。')
                    else:
                        question = input('文档问题（解析及对话可能计费）：').strip()
                        retry = text == '/document-retry'
                        if retry and input('确认再次上传请输入 RETRY：').strip() != 'RETRY':
                            print('已取消再次上传。')
                            continue
                        mode = 'work'
                        document.update(new_conversation=text == '/document-new', retry_upload=retry)
                        client.ask(sid, question, mode, document=document)
                elif text.startswith('/') and text != '/continue':
                    print(help_text)
                else:
                    client.ask(sid, text, mode, web_search=args.web_search, thinking=args.thinking)
            except ValueError as exc:
                print(exc)
    except (KeyboardInterrupt, EOFError):
        return
    except (ValueError, OSError, HTTPException) as exc:
        parser.exit(1, f'工作台请求失败：{exc}。可在网页中核对已提交的任务。\n')
