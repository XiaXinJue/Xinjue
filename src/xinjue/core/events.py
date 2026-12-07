"""核心只要求调用方能记录事件，不指定持久化方式。"""
from typing import Protocol


class EventRecorder(Protocol):
    def record(self, event: str, **data) -> None:
        """接收运行事件及其数据。"""
        ...
