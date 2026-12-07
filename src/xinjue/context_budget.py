"""兼容旧导入路径；实现已迁移至 core/context_budget.py。"""
import sys
from .core import context_budget as _implementation
sys.modules[__name__] = _implementation
