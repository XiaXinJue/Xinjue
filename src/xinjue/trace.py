"""兼容旧导入路径；实现已迁移至 storage/trace.py。"""
import sys
from .storage import trace as _implementation
sys.modules[__name__] = _implementation
