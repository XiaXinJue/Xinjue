"""Create and locate independent Git repositories for coding tasks."""
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4


def git(directory, *arguments, stdin=None, allowed_codes=(0,)):
    # A caller running inside a Git hook may have a different repository/index selected.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(directory), *arguments],
        capture_output=True, input=stdin, env=env,
    )
    if result.returncode not in allowed_codes:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip() or "Git 操作失败")
    return result.stdout.decode("utf-8", "replace")


def create_workspace(source, revision, task_root):
    source = Path(git(Path(source).resolve(), "rev-parse", "--show-toplevel").strip()).resolve()
    baseline = git(source, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip()
    dirty = bool(git(source, "status", "--porcelain", "--untracked-files=normal"))
    root = Path(task_root).resolve()
    if root.is_relative_to(source):
        raise ValueError("任务存储目录必须位于原仓库之外")
    root.mkdir(parents=True, exist_ok=True)
    task_id = uuid4().hex
    destination = root / task_id
    record = dict(task_id=task_id, source=str(source), baseline=baseline,
                  workspace=str(destination / "repo"), source_dirty=dirty,
                  input_scope="仅包含指定提交，排除原仓库暂存、未暂存和未跟踪的改动")
    # Publish the metadata and the complete checkout together.
    with TemporaryDirectory(dir=root) as temporary:
        staging = Path(temporary) / "task"
        repo = staging / "repo"
        repo.mkdir(parents=True)
        git(repo, "init", "--quiet")
        git(repo, "fetch", "--no-tags", "--depth=1", str(source), baseline)
        git(repo, "checkout", "--quiet", "--detach", baseline)
        (staging / "task.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        staging.rename(destination)
    return record


def workspace_record(task_id, task_root):
    if not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("无效任务编号")
    folder = Path(task_root).resolve() / task_id
    if not (folder / "task.json").is_file():
        raise ValueError("找不到编码任务，请核对任务编号与存储目录")
    record = json.loads((folder / "task.json").read_text(encoding="utf-8"))
    repo = folder / "repo"
    if repo.resolve() != repo or not (repo / ".git").is_dir():
        raise ValueError("编码任务工作区缺失")
    record["workspace"] = str(repo)
    return record


def inspect_workspace(task_id, task_root):
    record = workspace_record(task_id, task_root)
    repo = Path(record["workspace"])
    record["diff"] = git(repo, "diff", "--no-ext-diff", "--no-textconv", record["baseline"], "--")
    record["untracked_files"] = git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0")[:-1]
    return record
