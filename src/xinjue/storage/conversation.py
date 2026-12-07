"""User-visible conversation history, independent of the model's working context."""
import json

from ..messages import RECOVERY_MARKER
from .session_memory import SUMMARY_MARKER, atomic_text


def _path(session, name):
    path = session.directory / name
    if path.resolve() != path:
        raise ValueError('会话对话记录路径越界')
    return path


def _load(session, name):
    try:
        return json.loads(_path(session, name).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None


def _save(session, rows):
    data = {'version': 1, 'session_id': session.state['session_id'], 'messages': rows}
    atomic_text(_path(session, 'conversation.json'), json.dumps(data, ensure_ascii=False))


def _checkpoint_rows(session):
    return [{'role': m['role'], 'text': m['content']} for m in session.messages
            if m['role'] in ('user', 'assistant') and isinstance(m.get('content'), str)
            and m['content'] and not m.get('tool_calls')
            and not (m['role'] == 'assistant' and m['content'].startswith((SUMMARY_MARKER, RECOVERY_MARKER)))]


def _legacy_rows(session):
    state = session.state
    old = _load(session, 'browser-history.json')
    if old is None:
        rows = _checkpoint_rows(session)
    elif old['run_id'] == state.get('last_run_id'):
        rows = old['messages']
    else:
        # A pre-upgrade CLI turn may have followed the last browser receipt.
        # Anchor the newest turn by its stored run id, including repeated prompts.
        rows = old['messages']
        for row in rows:
            if row['role'] == 'assistant':
                row.setdefault('source_paths', {})
        checkpoint = _checkpoint_rows(session)
        prefix = f"{state['session_id']}/{state.get('last_run_id')}:"
        request = state.get('latest_request') or {}
        answer = state.get('latest_answer') or {}
        if request.get('source', '').startswith(prefix):
            latest = [{'role': 'user', 'text': request['text']}]
            if answer.get('source', '').startswith(prefix):
                latest.append({'role': 'assistant', 'text': answer['text']})
            previous = checkpoint[:-len(latest)] if checkpoint[-len(latest):] == latest else []
            visible = [{'role': row['role'], 'text': row['text']} for row in rows]
            for count in range(min(len(visible), len(previous)), 0, -1):
                if visible[-count:] == previous[:count]:
                    rows.extend(previous[count:])
                    break
            rows.extend(latest)
    paths = state.get('paths', {})
    latest = state.get('latest_answer') or {}
    run_id = state.get('last_run_id')
    prefix = f"{state['session_id']}/{run_id}:"
    if (rows and rows[-1]['role'] == 'assistant' and rows[-1]['text'] == latest.get('text')
            and latest.get('source', '').startswith(prefix)):
        row = rows[-1]
        row.setdefault('turn_id', run_id)
        if len(rows) > 1 and rows[-2]['role'] == 'user':
            rows[-2].setdefault('turn_id', row['turn_id'])
        investigation = state.get('investigation') or {}
        if investigation.get('source', '').startswith(prefix):
            row.setdefault('reads', investigation['data'].get('reads', []))
        if 'saved_reports' in state:
            row.setdefault('reports', state['saved_reports'])
    for index, row in enumerate(rows):
        previous = rows[index - 1] if index else None
        if row['role'] == 'assistant' and previous and previous['role'] == 'user':
            row.setdefault('turn_id', previous['turn_id'])
        else:
            row.setdefault('turn_id', f'legacy-{index}')
        if row['role'] == 'assistant':
            if 'reads' not in row or 'reports' not in row:
                row['evidence_unavailable'] = True
            row.setdefault('source_paths', {key: paths[key] for key in ('library_root', 'output_root') if key in paths})
    return rows


def messages_for(session):
    data = _load(session, 'conversation.json')
    if data is None:
        return _legacy_rows(session)
    if data.get('version') != 1 or data.get('session_id') != session.state['session_id']:
        raise ValueError('对话记录版本或会话编号不匹配')
    return data['messages']


def preferred_mode(session, rows):
    for row in reversed(rows):
        if row['role'] == 'user':
            return row.get('mode', 'work')
    return session.state.get('initial_mode', 'work')


def preserve_source_paths(session, previous, current):
    if any(previous.get(k) != current[k] for k in ('library_root', 'output_root')):
        if not _path(session, 'conversation.json').exists() and _path(session, 'browser-history.json').exists():
            _save(session, _legacy_rows(session))


def _answer(session, question, answer, status):
    run_id = question['turn_id']
    state = session.state
    evidence = state.get('investigation') or {}
    prefix = f"{state['session_id']}/{run_id}:"
    reads = evidence['data'].get('reads', []) if evidence.get('source', '').startswith(prefix) else []
    reports = state.get('saved_reports', []) if state.get('last_run_id') == run_id else []
    return {'role': 'assistant', 'turn_id': run_id, 'text': answer, 'status': status, 'mode': question.get('mode', 'work'),
            'reads': reads, 'reports': reports, 'source_paths': question['source_paths']}


def recover_turn(session, run_id=None):
    """Reconcile unfinished rows under exclusive ownership, or just one failed task."""
    if not _path(session, 'conversation.json').exists():
        return
    rows = messages_for(session)
    recovered = []
    state = session.state
    for row in rows:
        recovered.append(row)
        if run_id is not None and row.get('turn_id') != run_id:
            continue
        if row['role'] != 'user' or row.get('status') not in ('queued', 'pending'):
            continue
        status = row.pop('status')
        prefix = f"{state['session_id']}/{row['turn_id']}:"
        latest = state.get('latest_answer') or {}
        if status == 'queued':
            text, status = '排队期间服务已停止，本轮未开始。', 'interrupted'
        elif (state.get('last_run_id') == row['turn_id'] and state.get('status') in ('completed', 'stopped', 'truncated')
              and latest.get('source', '').startswith(prefix)):
            text, status = latest['text'], state['status']
        else:
            text, status = '本轮未完整保存，请核对后再继续。', 'interrupted'
        recovered.append(_answer(session, row, text, status))
    if len(recovered) != len(rows):
        _save(session, recovered)


def _question(run_id, question, paths, document, status, mode, continue_from):
    row = {'role': 'user', 'text': question, 'turn_id': run_id, 'status': status, 'source_paths': paths, 'mode': mode}
    if continue_from:
        row['continue_from'] = continue_from
    if document:
        row['document'] = document
    return row


def enqueue_turn(session, run_id, question, paths, document, mode='work', continue_from=None, *, image_id=None):
    with session.conversation_lock:
        rows = messages_for(session)
        row = _question(run_id, question, paths, document, 'queued', mode, continue_from)
        if image_id:
            row['image_id'] = image_id
        rows.append(row)
        _save(session, rows)


def begin_turn(session, run_id, question, paths, *, document=None, mode='work', continue_from=None):
    with session.conversation_lock:
        rows = messages_for(session)
        queued = next((row for row in rows if row.get('turn_id') == run_id), None)
        if queued is None:
            if any(row.get('status') == 'pending' for row in rows):
                recover_turn(session)
                rows = messages_for(session)
            rows.append(_question(run_id, question, paths, document, 'pending', mode, continue_from))
        elif queued.get('status') == 'queued' and queued['text'] == question and queued.get('mode', 'work') == mode and queued.get('continue_from') == continue_from:
            queued['status'] = 'pending'
        else:
            raise ValueError('任务编号与排队记录不匹配')
        _save(session, rows)


def finish_turn(session, result, *, chat_metadata=None):
    with session.conversation_lock:
        rows = messages_for(session)
        for index, question in enumerate(rows):
            if question.get('turn_id') == result.run_id and question.get('status') == 'pending':
                question.pop('status')
                answer = _answer(session, question, result.answer, result.status)
                if chat_metadata:
                    answer.update(chat_metadata)
                if result.document_issue:
                    answer['document_issue'] = result.document_issue
                rows.insert(index + 1, answer)
                _save(session, rows)
                return
        raise ValueError('对话记录与当前轮次不匹配')
