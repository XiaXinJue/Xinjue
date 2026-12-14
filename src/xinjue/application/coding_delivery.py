"""Publish immutable repair patches and query persisted CLI progress."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .coding_workspace import workspace_record


class RepairBusy(ValueError):
    pass


@contextmanager
def repair_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "writer.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RepairBusy("该任务已有修复正在执行") from exc
        yield


def export_patch(repo, baseline, destination):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    with TemporaryDirectory(dir=destination.parent) as temp:
        index = Path(temp) / "index"
        shutil.copyfile(repo / ".git" / "index", index)
        env["GIT_INDEX_FILE"] = str(index)

        def run(*args):
            result = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True)
            if result.returncode:
                raise ValueError(result.stderr.decode("utf-8", "replace"))
            return result.stdout

        run("add", "-A", "--", ".")
        # Copying the index advances its timestamp. Same-size edits made in
        # the checkout second may now look clean to Git's stat cache.
        run("add", "--renormalize", "--", ".")
        options = ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames"]
        files = run(*options, "--name-only", "-z", baseline, "--").decode("utf-8").split("\0")[:-1]
        data = run(*options, "--full-index", "--binary", "--no-color", baseline, "--")
        patch = Path(temp) / "delivery.patch"
        patch.write_bytes(data)
        patch.replace(destination)
    return dict(patch_path=str(destination), changed_files=files)


def summarize(path):
    summary = dict(repair_id=path.stem, status="running", action="starting", model_calls=0,
                   tests=[], edited_files=[], trace=str(path))
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                break  # A writer may still be appending this event.
            entry = json.loads(line)
            event, data = entry["event"], entry["data"]
            if event == "run_start":
                summary.update(started=entry["time"], request=data.get("request"),
                               max_calls=data.get("max_calls"))
            elif event == "progress":
                summary.update(data)
            elif event == "tool_result":
                if data.get("test"):
                    summary["tests"].append(data["test"])
                for name in data.get("edited_files", []):
                    if name not in summary["edited_files"]:
                        summary["edited_files"].append(name)
            elif event == "run_end":
                summary.update(data, ended=entry["time"], action="finished")
    return summary


def repair_report(task_id, task_root, *, stop=False, include_diff=False, repair_id=None):
    record = workspace_record(task_id, task_root)
    directory = Path(record["workspace"]).parent / "repairs"
    history = [summarize(path) for path in directory.glob("*.jsonl")]
    history.sort(key=lambda item: item.get("started", ""))
    owner = directory / "owner"
    active = None
    if owner.is_file():
        try:
            with repair_lock(directory):
                pass
        except RepairBusy:
            active = owner.read_text(encoding="ascii")
    for item in history:
        if item["status"] == "running":
            marker = directory / (item["repair_id"] + ".stop")
            if item["repair_id"] != active:
                item["status"] = "interrupted"
            elif stop or marker.exists():
                if stop:
                    marker.touch()
                item["status"] = "stop_requested"
    if repair_id and not re.fullmatch("[0-9a-f]{32}", repair_id):
        raise ValueError("无效修复编号")
    latest = next((row for row in reversed(history) if not repair_id or row["repair_id"] == repair_id), None)
    if repair_id and latest is None:
        raise ValueError("该任务没有对应的修复记录")
    if latest and latest.get("workspace_version"):
        from .coding_repair import workspace_version
        current = workspace_version(Path(record["workspace"]), record["baseline"])
        latest = dict(latest, workspace_matches_delivery=current == latest["workspace_version"])
    if include_diff and latest and latest.get("patch_path"):
        latest = dict(latest, diff=(directory / (latest["repair_id"] + ".patch")).read_bytes().decode("utf-8", "replace"))
    return dict(task_id=task_id, baseline=record["baseline"], workspace=record["workspace"],
                history=[{k: row.get(k) for k in ("repair_id", "started", "status", "edited_files",
                                                   "patch_path")} for row in history], latest=latest)
