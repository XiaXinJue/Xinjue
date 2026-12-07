"""Read-only session details and evidence resolved from the originating turn."""
from pathlib import Path

from .document_service import continuation_turn
from ..knowledge.documents import line_range
from ..paths import PROJECT_ROOT
from ..storage.conversation import messages_for, preferred_mode


class MissingReceipt(LookupError):
    """The requested source or report cannot be located from saved receipts."""


class SourceVersionChanged(ValueError):
    """The current file differs from the recorded read."""


def session_detail(stored, jobs):
    state = stored.state
    history = messages_for(stored)
    history = [{k: v for k, v in row.items() if k != 'server_tool_calls'} for row in history]
    if not jobs:
        for row in history:
            if row.get('status') in ('queued', 'pending'):
                row['status'] = 'unconfirmed'
    paths = state.get('paths', {})
    return {'id': state['session_id'], 'messages': history, 'mode': preferred_mode(stored, history),
            'library': paths.get('library_root') or str(PROJECT_ROOT / 'workspace'),
            'output_root': paths.get('output_root') or str(stored.directory / 'outputs'),
            'document': (state.get('active_document') or {}).get('path'),
            'continue_from': None if jobs else continuation_turn(history, state.get('active_document')),
            'job': jobs[0] if jobs else None, 'jobs': jobs, 'status': state['status']}


def _receipt_rows(stored, turn, message):
    history = messages_for(stored)
    if turn is not None:
        return [row for row in history if row['role'] == 'assistant' and row.get('turn_id') == turn]
    if message is None:
        return history
    return history[message:message + 1] if message >= 0 else []


def read_source(stored, item, *, turn=None, message=None):
    if turn is None and message is None:
        raise MissingReceipt('没有该回读记录')
    rows = _receipt_rows(stored, turn, message)
    if len(rows) != 1 or not 0 <= item < len(rows[0].get('reads', [])):
        raise MissingReceipt('没有该回读记录')
    row = rows[0]
    ref = row['reads'][item]
    library = row.get('source_paths', {}).get('library_root')
    if not library:
        raise MissingReceipt('此旧引用缺少原资料目录记录')
    lines, _, stats = line_range(Path(library), ref['path'], ref['start_line'], ref['end_line'])
    version = stats['sha256']
    if ref['sha256'] != version:
        raise SourceVersionChanged('文件版本已变化，请重新核对')
    return '\n'.join(lines)


def report_path(stored, name, *, turn=None, message=None):
    rows = _receipt_rows(stored, turn, message)
    matches = [row.get('source_paths', {}).get('output_root') for row in rows if name in row.get('reports', [])]
    if not all(matches):
        raise MissingReceipt('此旧报告缺少原输出目录记录')
    roots = {Path(path).resolve() for path in matches}
    if len(roots) != 1:
        raise MissingReceipt('没有唯一匹配的报告保存回执')
    root = roots.pop()
    path = (root / name).resolve()
    if Path(name).name != name or path.parent != root or not path.is_file():
        raise MissingReceipt('没有该报告的保存回执')
    return path
