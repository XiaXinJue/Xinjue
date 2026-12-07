"""兼容旧导入路径；实现已迁移至 core/context_compression.py。"""
import sys
from .core import context_compression as _implementation
sys.modules[__name__] = _implementation
