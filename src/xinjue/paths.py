"""集中定义项目路径，避免模块迁移改变会话和日志位置。"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
