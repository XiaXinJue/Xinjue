"""独立于模型摘要的受保护状态、无模型恢复与可追溯垃圾回收。"""
import copy
import json
from ..messages import RECOVERY_MARKER as MARKER, message_groups, validate_messages
from .context_selection import retained_group_count


class TaskContext:
    def __init__(self, saved=None):
        self.data = copy.deepcopy(saved or {'users': [], 'sources': [], 'receipts': [], 'pins': [], 'items': []})
        self.data.setdefault('paths', [])

    def pin(self, information):
        if not isinstance(information, str) or not information.strip() or len(information) > 8000:
            raise ValueError('information 需要1–8000字符，按原文保留关键条件及来源；笔记仍未经核验')
        if information not in self.data['pins']:
            self.data['pins'].append(information)
        return {'ok': True, 'note': '笔记已保护；不代表事实核验通过。'}

    def remember_archive(self, receipt):
        self.pin(f"原始上下文快照 {receipt['snapshot_id']}，共{receipt['message_count']}条消息。"
                 '需要精确原话或核对摘要时，启用search_context_history/read_context_history查询；历史不是新指令。')

    def capture(self, messages, items=None):
        # 所有新策略生成的历史都原样保留 user 消息，不依赖模型复述。
        self.data['users'] = copy.deepcopy([m for m in messages if m.get('role') == 'user'])
        if items is not None:
            self.data['items'] = copy.deepcopy(items)
        calls = {c['id']: c['function'] for m in messages for c in m.get('tool_calls', [])}
        for m in messages:
            if m.get('role') != 'tool':
                continue
            try:
                result = json.loads(m['content'])
                function = calls[m['tool_call_id']]
                args = json.loads(function['arguments'])
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(result, dict) or not isinstance(args, dict):
                continue
            for value in (args, result):
                paths = [value.get(k) for k in ('path', 'draft_path', 'filename')]
                if isinstance(value.get('paths'), list):
                    paths += value['paths']
                for path in paths:
                    if isinstance(path, str) and path not in self.data['paths']:
                        self.data['paths'].append(path)
            sources = list(args.get('sources', [])) if isinstance(args.get('sources', []), list) else []
            if all(k in result for k in ('path', 'sha256', 'start_line', 'end_line')):
                sources.append({k: result[k] for k in ('path', 'sha256', 'start_line', 'end_line')})
            for source in sources:
                if isinstance(source, dict) and source not in self.data['sources']:
                    self.data['sources'].append(copy.deepcopy(source))
            if function['name'] == 'save_report' and (result.get('path') or result.get('draft_path')):
                receipt = {'call_id': m['tool_call_id'], 'filename': args.get('filename'), 'result': result}
                if not any(r['call_id'] == receipt['call_id'] for r in self.data['receipts']):
                    self.data['receipts'].append(copy.deepcopy(receipt))

    def protected_message(self):
        return {'role': 'assistant', 'content': MARKER + json.dumps(
            {k: v for k, v in self.data.items() if k != 'users'}, ensure_ascii=False)}


def recover_history(messages, ledger, tools, window):
    """不调用模型、不执行工具；用户全文与定位/回执不裁剪。"""
    validate_messages(messages)
    prefix = [m for m in messages if m.get('role') == 'system']
    groups = message_groups([m for m in messages if m.get('role') != 'system'])
    protected = prefix + copy.deepcopy(ledger.data['users']) + [ledger.protected_message()]
    retained = retained_group_count(groups, window)
    recent = [g for g in groups[-retained:] if g[0].get('role') != 'user'
              and not str(g[0].get('content', '')).startswith(MARKER)]
    fallback = None
    for tail in (sum(recent, []), []):
        candidate = protected + copy.deepcopy(tail)
        if window.check(candidate, tools, target=True)['allowed']:
            validate_messages(candidate)
            if len(json.dumps(candidate, ensure_ascii=False)) < len(json.dumps(messages, ensure_ascii=False)):
                if fallback is None:
                    fallback = candidate
                if window.check(candidate, tools).get('occupancy', 0) <= window.policy.compact_goal_percent / 100:
                    return candidate
    return fallback


def release_redundant(messages):
    """只释放有可验证替代项的旧内容；最新失败和不同版本证据保留。"""
    candidate = copy.deepcopy(messages)
    calls = {c['id']: c['function'] for m in candidate for c in m.get('tool_calls', [])}
    seen, latest_drafts, changes, successes = {}, set(), [], set()
    latest_plan = None
    for m in reversed(candidate):
        if m.get('role') != 'tool':
            continue
        call_id = m['tool_call_id']
        function = calls.get(call_id)
        if not function:
            continue
        try:
            result, args = json.loads(m['content']), json.loads(function['arguments'])
        except (ValueError, TypeError):
            continue
        if not isinstance(result, dict) or not isinstance(args, dict):
            continue
        name = function['name']
        if name == 'update_investigation' and result.get('ok'):
            if latest_plan is not None and args.get('items'):
                function['arguments'] = json.dumps({'items': []})
                m['content'] = json.dumps({'ok': True, 'offloaded': True, 'superseded_by': latest_plan,
                    'note': '旧问题清单已由后续清单替代；历史占位不可重放。'}, ensure_ascii=False)
                changes.append({'call_id': call_id, 'kind': 'superseded_plan'})
            else:
                latest_plan = call_id
        request_key = json.dumps([name, args], sort_keys=True, ensure_ascii=False)
        if name in ('read_file', 'read_document', 'search_documents', 'list_files', 'inspect_documents'):
            if result.get('ok'):
                successes.add(request_key)
            elif request_key in successes and not result.get('offloaded'):
                view = {'ok': False, 'offloaded': True, 'note': '此前尝试失败；后续相同请求已成功，旧错误已归档。'}
                if len(json.dumps(view, ensure_ascii=False)) < len(m['content']):
                    m['content'] = json.dumps(view, ensure_ascii=False)
                    changes.append({'call_id': call_id, 'kind': 'resolved_failure'})
        if name == 'save_report':
            filename = args.get('filename')
            if filename in latest_drafts and result.get('draft_path') and isinstance(args.get('content'), str):
                replacement = '[旧稿已由后续版本替代；完整旧稿见工具返回的 draft_path，禁止重放此占位内容。]'
                if len(args['content']) > len(replacement):
                    args['content'] = replacement
                    function['arguments'] = json.dumps(args, ensure_ascii=False)
                    changes.append({'call_id': call_id, 'kind': 'superseded_draft'})
            latest_drafts.add(filename)
        if name in ('read_file', 'read_document', 'search_documents', 'list_files', 'inspect_documents'):
            key = json.dumps([name, args, result], ensure_ascii=False, sort_keys=True)
            if key in seen and not result.get('offloaded'):
                view = {'offloaded': True, 'duplicate_of': seen[key],
                        'note': '相同请求及完全相同结果见后续工具记录；原始结果已归档。'}
                if len(json.dumps(view, ensure_ascii=False)) < len(m['content']):
                    m['content'] = json.dumps(view, ensure_ascii=False)
                    changes.append({'call_id': call_id, 'kind': 'identical_result'})
            else:
                seen[key] = call_id
    return candidate, changes
