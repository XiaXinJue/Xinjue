"""Replay against a trusted Python repository and an external JSON oracle."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from .coding_workspace import create_workspace, git
from .coding_tests import CodingTestRunner
from .coding_repair import workspace_version

PROBE = """import importlib, json, sys
spec = json.load(sys.stdin)
fn = getattr(importlib.import_module(spec["module"]), spec["function"])
print(json.dumps([fn(*args) for args in spec["inputs"]], allow_nan=False))
"""


def verify(directory, task):
    data = Path(task["suite"]).read_bytes()
    if sha256(data).hexdigest() != task["suite_hash"]:
        raise ValueError("独立用例已变化")
    suite = json.loads(data)
    cases = suite["cases"]
    if (set(row["rule"] for row in cases) != task["rules"].keys()
            or len({row["id"] for row in cases}) != len(cases)):
        raise ValueError("独立用例必须逐条覆盖规则且编号唯一")
    last = task["repairs"][-1]
    patch = Path(last["patch_path"]).read_bytes()
    clean = create_workspace(task["repo"], task["baseline"], directory / "checks")
    repo = Path(clean["workspace"])
    if patch:
        git(repo, "apply", "-", stdin=patch)
    version = workspace_version(repo, task["baseline"])
    public = CodingTestRunner(repo).run_tests()
    probe = dict(module=suite["module"], function=suite["function"], inputs=[r["args"] for r in cases])
    output = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", PROBE], cwd=repo,
                            input=json.dumps(probe).encode(), capture_output=True, timeout=30)
    actual = json.loads(output.stdout) if not output.returncode else [None]*len(cases)
    failed = set()
    for row, value in zip(cases, actual, strict=True):
        expected = row["expected"]
        row.update(actual=value, passed=not output.returncode and type(expected) is type(value) and expected == value)
        if not row["passed"]:
            failed.add(row["rule"])
    stable = version == last["workspace_version"] == workspace_version(repo, task["baseline"])
    return dict(passed=stable and public["ok"] and not failed, failed=sorted(failed), cases=cases,
                public=public, stable=stable, repair_id=last["repair_id"], clean_id=clean["task_id"],
                patch_sha256=sha256(patch).hexdigest(), suite_sha256=task["suite_hash"],
                error=output.stderr.decode("utf8", "replace")[-1500:])


def integer_gaps(rules, rows):
    """Check unambiguous single-integer interfaces with an explicit numeric boundary."""
    import re
    gaps = {}
    for key, rule in rules.items():
        if "整数" not in rule["quote"]:
            continue
        limits = set(re.findall(r"(?:超过|低于|满|达到|不超过|[<>≤≥]=?)\s*(\d+)(?![.\d])", rule["quote"]))
        selected = [r["args"] for r in rows if r["rule"] == key]
        numbers = [[x for x in args if type(x) in (int, float)] for args in selected]
        if not numbers or any(len(items) != 1 for items in numbers):
            continue
        values = {items[0] for items in numbers if type(items[0]) is int}
        required = {int(n)+i for n in limits for i in (-1, 0, 1) if int(n)+i >= 0}
        missing = required - values
        if missing or any(type(items[0]) is float for items in numbers):
            gaps[key] = sorted(missing)
    return gaps


def generate_suite(directory, task, files, ask):
    """Only expose public signatures to the case designer, never execute generated code."""
    import ast
    signatures = {}
    for name, lines in files.items():
        if "/" in name or not name[:-3].isidentifier() or name.startswith("test"):
            continue
        for node in ast.parse("\n".join(lines)).body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                signatures[name[:-3], node.name] = ast.unparse(node.args)
    if not signatures:
        raise ValueError("自动自验需要仓库根目录的公开 Python 函数")
    prompt = """按制度和函数接口设计 JSON 行为用例，不生成代码。选择一个入口，覆盖全部规则、
边界两侧、相等和例外。返回 {"module":"模块名","function":"函数名","cases":[
{"id":"唯一编号","rule":"R01","args":[位置参数],"expected":"JSON 预期值"}]}。
严格遵守原文单位和输入域。整数边界必须使用相邻整数，禁止使用小数。保留布尔和数字类型。module 与 function 原样复制接口字段，禁止添加 .py、模块前缀或括号。
无法确定接口或预期时返回 {"error":"原因"}。"""
    options = [dict(module=m, function=f, parameters=args) for (m, f), args in signatures.items()]
    suite = ask(prompt, dict(goal=task["goal"], rules=task["rules"], signatures=options))
    if not suite.get("error") and (suite.get("module"), suite.get("function")) not in signatures:
        suite = ask(prompt, dict(goal=task["goal"], rules=task["rules"], signatures=options,
                                 correction="入口不存在，请从 signatures 中逐字复制 module 和 function"))
    if (suite.get("module"), suite.get("function")) not in signatures:
        raise ValueError(suite.get("error") or "自验入口不在公开函数中")
    audit = ask("""复核 JSON 用例是否符合原文，检查参数类型、单位、取值范围、条款编号、预期及边界覆盖。
整数规则须含阈值和上下相邻整数，不能使用小数。仅返回 {"valid":true} 或
{"valid":false,"reason":"问题","corrected":[完整修正后的用例数组]}。禁止更改函数入口。""",
                dict(goal=task["goal"], rules=task["rules"], suite=suite))
    if audit.get("valid") is not True:
        if not audit.get("corrected"):
            raise ValueError(audit.get("reason") or "用例复核未通过")
        task["case_correction"] = audit.get("reason")
        suite["cases"] = audit["corrected"]
    rows = suite.get("cases", [])
    if (not 1 <= len(rows) <= 100 or any(not isinstance(r.get("args"), list)
            or not isinstance(r.get("id"), str) or not r["id"] or "expected" not in r for r in rows)
            or len({r["id"] for r in rows}) != len(rows)
            or {r.get("rule") for r in rows} != task["rules"].keys()):
        raise ValueError("自验用例格式错误或规则覆盖不足")
    gaps = integer_gaps(task["rules"], rows)
    if gaps:
        correction = ask("""输入必须为整数。按 missing 为每条规则补齐列出的每个整数输入，去掉小数，
保留原有合法用例和编号。返回 {"cases":[全部完整用例]}，每行包含 id, rule, args, expected。""",
                         dict(rules=task["rules"], cases=rows, missing=gaps))
        rows = correction["cases"]
        if (not 1 <= len(rows) <= 100 or any(not isinstance(r.get("args"), list)
                or not isinstance(r.get("id"), str) or not r["id"] or "expected" not in r for r in rows)
                or len({r["id"] for r in rows}) != len(rows)
                or {r.get("rule") for r in rows} != task["rules"].keys()
                or integer_gaps(task["rules"], rows)):
            raise ValueError("整数边界用例仍不完整，请提供外部验收用例")
        suite["cases"] = rows
    data = json.dumps(suite, ensure_ascii=False, allow_nan=False).encode()
    fingerprint = sha256(data).hexdigest()
    path = directory / (fingerprint + ".json")
    path.write_bytes(data)
    task.update(suite=str(path), suite_hash=fingerprint, suite_origin="generated", generated_cases=suite)
