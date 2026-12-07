"""旧路径兼容入口；业务实现位于 storage，请求拼装位于 core。"""
from .storage import session_memory as _implementation
from .core.request_context import with_retrieved_context

__all__ = [name for name in dir(_implementation) if not name.startswith('_')] + ['with_retrieved_context']


def __getattr__(name):
    return getattr(_implementation, name)
