"""Xinjue模块。"""
import json
import copy
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4


from ..paths import PROJECT_ROOT

RUNS_DIR = PROJECT_ROOT / "runs"


class Trace:
    """保存逐任务JSONL事件，同步会话存储并通知界面监听器。"""
    def __init__(self, *, session=None, on_event=None, runs_root=None, run_id=None) -> None:
        """创建运行ID和日志路径；session可同步存储，on_event可接收运行事件。"""
        self.session = session
        self.on_event = on_event
        self.last_status = None
        self.observer_errors = []
        self.run_id = uuid4().hex if run_id is None else UUID(run_id).hex
        self.sequence = 0

        root = Path(runs_root) if runs_root is not None else RUNS_DIR
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / f"{self.run_id}.jsonl"

    def record(self, event: str, **data) -> None:
        """追加事件，保存会话检查点，再发送事件深拷贝给界面。

        持久化异常向上抛出；监听器异常保存在observer_errors，避免中断任务。
        run_end更新last_status供应用服务返回。"""
        self.sequence += 1

        entry = {
            "run_id": self.run_id,
            "sequence": self.sequence,
            "time": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "data": data,
        }

        with self.path.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(entry, ensure_ascii=False) + "\n"
            )
        if self.session is not None:
            self.session.record_event(entry)

        if event == "run_end":
            self.last_status = data.get("status")
        if self.on_event is not None:
            try:
                self.on_event(copy.deepcopy(entry))
            except Exception as exc:
                self.observer_errors.append(type(exc).__name__)
