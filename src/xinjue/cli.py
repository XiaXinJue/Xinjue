"""兼容启动入口：python -m src.xinjue.cli。界面实现位于interfaces。"""
import sys
from .interfaces import cli as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
