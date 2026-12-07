"""兼容旧导入路径；实现已迁移至 core/agent.py。"""
import sys
from .core import agent as _implementation
sys.modules[__name__] = _implementation
