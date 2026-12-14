"""Model tools bound to one persisted coding workspace."""
from hashlib import sha256
from difflib import unified_diff
import os
from pathlib import Path, PureWindowsPath
import re

from .coding_workspace import git, workspace_record
from .coding_tests import CodingTestRunner
from ..tools.documents import definition


def safe_path(repo, name):
    if not isinstance(name, str) or not name or any(ord(c) < 32 or c in '\\:<>"|?*' for c in name):
        raise ValueError("需要仓库内的相对文件路径")
    target = repo
    for part in name.split("/"):
        if (not part or part.endswith((" ", ".")) or part.casefold() == ".git"
                or re.fullmatch(r"git~\d+", part, re.I) or PureWindowsPath(part).is_reserved()):
            raise ValueError("不支持该工作区路径")
        target = target / part
        if target.is_symlink() or target.resolve() != target or (target / ".git").exists():
            raise ValueError("路径经过链接或嵌套仓库")
    if target.resolve() != target or (target.exists() and not target.is_file()):
        raise ValueError("需要工作区内的普通文件")
    return target


def positive(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"分页参数应为 1 到 {maximum}")
    return value


def source_bytes(path):
    with path.open("rb") as stream:
        data = stream.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024 or b"\0" in data:
        raise ValueError("仅支持 4 MiB 以内的 UTF-8 源码文件")
    return data


class CodingTools:
    def __init__(self, record):
        self.repo = Path(record["workspace"])
        self.baseline = record["baseline"]

    def read_code(self, path, start_line=1, limit=80):
        positive(start_line, 2**31-1)
        positive(limit, 200)
        data = source_bytes(safe_path(self.repo, path))
        lines = data.decode("utf-8").splitlines()
        selected = lines[start_line-1:start_line-1+limit]
        return dict(ok=True, path=path, sha256=sha256(data).hexdigest(), start_line=start_line,
                    lines=selected, total_lines=len(lines), has_more=start_line-1+limit < len(lines))

    def search_code(self, query, offset=0, limit=40):
        if not isinstance(query, str) or not query or type(offset) is not int or offset < 0:
            raise ValueError("需要非空查询和非负 offset")
        positive(limit, 100)
        names = git(self.repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        matches = []
        skipped = 0
        for name in sorted(set(names.split("\0")) - {""}):
            try:
                lines = source_bytes(safe_path(self.repo, name)).decode("utf-8").splitlines()
            except (ValueError, OSError):
                skipped += 1
                continue
            for number, line in enumerate(lines or [""], 1):
                if query in line or (number == 1 and query in name):
                    if offset:
                        offset -= 1
                    elif len(matches) == limit:
                        return dict(ok=True, matches=matches, has_more=True, skipped_files=skipped)
                    else:
                        matches.append(dict(path=name, line=number, text=line[:500]))
        return dict(ok=True, matches=matches, has_more=False, skipped_files=skipped)

    def apply_patch(self, files):
        if not isinstance(files, list) or not 1 <= len(files) <= 64:
            raise ValueError("一次补丁需要 1–64 个文件")
        # Serialise cooperating writers across CLI/model processes; OS releases on exit.
        with (self.repo.parent / "patch.lock").open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sections = []
            targets = set()
            for row in files:
                if not isinstance(row, dict) or set(row) not in (
                    {"path", "expected_sha256", "hunks", "operation"},
                    {"path", "expected_sha256", "replacement", "operation"},
                ):
                    raise ValueError("文件补丁字段不完整")
                name, op = row["path"], row["operation"]
                target = safe_path(self.repo, name)
                if target in targets or op not in ("add", "modify", "delete"):
                    raise ValueError("重复路径或未知补丁操作")
                targets.add(target)
                if any(parent.exists() and not parent.is_dir() for parent in target.parents):
                    raise ValueError("目标父路径不是目录")
                data = source_bytes(target) if target.exists() else None
                version = sha256(data).hexdigest() if data is not None else None
                if version != row["expected_sha256"] or (version is None) != (op == "add"):
                    raise ValueError(f"{name} 版本冲突，请重新读取")
                hunks = row.get("hunks")
                if "replacement" in row:
                    edit = row["replacement"]
                    if (op != "modify" or not isinstance(edit, dict) or set(edit) != {"old", "new"}
                            or not all(isinstance(value, str) for value in edit.values()) or not edit["old"]):
                        raise ValueError("replacement 需要非空 old 和字符串 new，仅用于 modify")
                    original = data.decode("utf-8").replace("\r\n", "\n")
                    if original.count(edit["old"]) != 1:
                        raise ValueError("old 必须精确匹配唯一一处原文，请重新读取上下文")
                    changed = original.replace(edit["old"], edit["new"], 1)
                    delta = list(unified_diff(original.splitlines(True), changed.splitlines(True)))
                    hunks = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                                    for line in delta[2:])
                if (not isinstance(hunks, str) or not hunks.startswith("@@ ")
                        or "\0" in hunks or "\r" in hunks
                        or any(not re.match(r"^(?:@@ |[ +\-]|\\ No newline at end of file$)", line)
                               for line in hunks.splitlines())
                        or re.search(r"^--- .*\n\+\+\+ ", hunks, re.M)):
                    raise ValueError("hunks 仅接受统一差异的文本区块")
                old = "/dev/null" if op == "add" else "a/" + name
                new = "/dev/null" if op == "delete" else "b/" + name
                sections.append(f"--- {old}\t\n+++ {new}\t\n" + hunks.rstrip("\n") + "\n")
            if any(targets.intersection(target.parents) for target in targets):
                raise ValueError("同一补丁不能同时将路径用作文件和目录")
            patch = "".join(sections).encode()
            git(self.repo, "apply", "--whitespace=nowarn", "-", stdin=patch)
        return dict(ok=True, paths=[row["path"] for row in files])

    def show_diff(self, start_line=1, limit=200):
        positive(start_line, 2**31-1)
        positive(limit, 500)
        options = ["--no-ext-diff", "--no-textconv", "--no-color"]
        chunks = [git(self.repo, "diff", *options, self.baseline, "--")]
        for name in git(self.repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0")[:-1]:
            safe_path(self.repo, name)
            chunks.append(git(self.repo, "diff", *options, "--no-index", "--", "/dev/null", name,
                              allowed_codes=(0, 1)))
        lines = "".join(chunks).splitlines()
        return dict(ok=True, lines=lines[start_line-1:start_line-1+limit],
                    total_lines=len(lines), has_more=start_line-1+limit < len(lines))


def coding_registry(task_id, task_root):
    tools = CodingTools(workspace_record(task_id, task_root))
    runner = CodingTestRunner(tools.repo)
    string = {"type": "string"}
    integer = {"type": "integer"}
    file_fields = dict(path=string, expected_sha256={"type": ["string", "null"]},
                       operation={"type": "string", "enum": ["add", "modify", "delete"]}, hunks=string,
                       replacement={"type": "object", "properties": {"old": string, "new": string},
                                    "required": ["old", "new"], "additionalProperties": False})
    specs = [
        ("search_code", "按字面搜索源文件名和代码，返回行号。", dict(query=string, offset=integer, limit=integer), ["query"]),
        ("read_code", "分页读取 UTF-8 源码，返回起始行号和修改前的 SHA-256。", dict(path=string, start_line=integer, limit=integer), ["path"]),
        ("apply_patch", "modify 推荐传 replacement={old:唯一原文,new:替换文字}；或使用统一差异 hunks。两者只选一种。新增文件指纹为 null。",
         {"files": {"type": "array", "items": {"type": "object", "properties": file_fields,
                                               "required": ["path", "expected_sha256", "operation"], "additionalProperties": False}}}, ["files"]),
        ("show_diff", "分页查看相对基线的差异，包括未跟踪文件。", dict(start_line=integer, limit=integer), []),
    ]
    def handler(method):
        def call(**kwargs):
            try:
                return method(**kwargs)
            except OSError as exc:
                raise ValueError(str(exc)) from exc
        return call
    registry = {name: dict(definition=definition(name, desc, props, required), handler=handler(getattr(tools, name)))
            for name, desc, props, required in specs}
    registry["run_tests"] = dict(definition=definition("run_tests",
        "在受信任的任务仓库运行 tests/ 中的 unittest。selector 可填用例 ID 或方法名，省略时运行整组。",
        dict(selector=string, timeout_seconds=integer), []), handler=handler(runner.run_tests))
    registry["read_test_log"] = dict(definition=definition("read_test_log",
        "按字节分页读取本任务的测试日志，同时返回运行结果。",
        dict(run_id=string, offset=integer, limit=integer), ["run_id"]), handler=handler(runner.read_test_log))
    return registry
