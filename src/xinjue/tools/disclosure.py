"""核心工具常驻，辅助工具通过一个短目录按需启用。"""
import copy
from .documents import definition

CORE_TOOLS = frozenset(('list_files', 'read_file', 'read_document', 'search_documents', 'save_report'))
PURPOSES = {'calculate': '计算表达式', 'inspect_documents': '统计指定资料规模',
            'update_investigation': '记录待答问题与证据状态', 'pin_context': '保留跨压缩关键笔记',
            'search_context_history': '检索原始上下文备份', 'read_context_history': '回读历史消息原文'}


class ToolDisclosure:
    def __init__(self, registry, enabled=True):
        self.registry = dict(registry)
        self.enabled = enabled
        self.active = set(registry) & CORE_TOOLS if enabled else set(registry)
        self.order = [n for n in registry if n in self.active]

    def activate(self, names):
        if not isinstance(names, list) or not names or any(not isinstance(n, str) or n not in self.registry for n in names):
            raise ValueError('names 必须是目录中的工具名列表')
        group = {'inspect_documents', 'update_investigation', 'pin_context'}
        requested = set(names)
        if requested & group:
            requested |= group & set(self.registry)
        history = {'search_context_history', 'read_context_history'}
        if requested & history:
            requested |= history & set(self.registry)
        added = [n for n in self.registry if n in requested and n not in self.active]
        self.order.extend(added)
        self.active.update(requested)
        return {'ok': True, 'enabled': sorted(requested), 'note': '完整定义从下一次模型请求起提供，本轮保持启用。'}

    def visible(self):
        result = {n: self.registry[n] for n in self.order if n in CORE_TOOLS or not self.enabled}
        hidden = [n for n in self.registry if n not in CORE_TOOLS]
        if self.enabled and hidden:
            catalog = '；'.join(n + ': ' + PURPOSES.get(n, '扩展工具') for n in hidden)
            result['enable_tools'] = {'definition': definition('enable_tools',
                '按需启用辅助工具，下一次请求获得完整参数。目录：' + catalog,
                {'names': {'type': 'array', 'minItems': 1, 'items': {'type': 'string', 'enum': hidden}}}, ['names']),
                'handler': self.activate}
        result.update({n: self.registry[n] for n in self.order if n not in result})
        return copy.copy(result)
