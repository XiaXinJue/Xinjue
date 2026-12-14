"""Live synthetic end-to-end task."""
import sys
from uuid import uuid4
from .fixture import HERE, prepare
from src.xinjue.application.orchestrator import intake, run, status

if __name__ == "__main__":
    batch = HERE.parents[1] / "eval_runs" / "integrated_v2" / uuid4().hex
    repo = batch / "source"
    prepare(repo)
    root = batch / "tasks"
    task = intake("按照制度修复一类城市住宿普通和专项审批，返回 free 免审批、review 需审批、special 专项。",
                  "integrated", HERE / "full", repo, True, root)
    key = task["task_id"]
    print(root / key, flush=True)
    suite = HERE / "cases.json" if "--verify" in sys.argv else None
    status(root, key, stop=True)
    assert run(root, key)["status"] == "stopped"
    result = run(root, key, resume=True, suite=suite)
    print(result["status"], result["calls"], result.get("questions"))
    for repair in result["repairs"]:
        print(repair["status"], repair["detail"][:300])
    assert result["status"] == ("completed" if suite else "candidate")
