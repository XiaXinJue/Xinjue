"""Frozen first attempts. No development fixture is used in this batch."""
from pathlib import Path
from time import monotonic
import json
from .fixture import HERE, digest, git
from src.xinjue.application.orchestrator import intake, run, load

# category, policy, body, hidden inputs and expected outputs, optional helper module
TASKS = [
 ("threshold", "包裹重量按整数克计，达到 3200 克即标记重件。",
  "return x > 3200", [(3199, False), (3200, True), (3201, True)]),
 ("threshold", "仓库货架余量按整件计，仅低于 17 件时发出告警。",
  "return x <= 17", [(16, True), (17, False), (18, False)]),
 ("exception", "借书超过 21 天算逾期，但校外交流生（flag 为真）超过 45 天才算逾期。",
  "return x > 21", [(21, False, False), (22, False, True), (45, True, False), (46, True, True)]),
 ("exception", "普通工单等待满 8 小时升级，紧急工单（flag 为真）立即升级，不限等待时长。",
  "return x >= 8", [(0, True, True), (7, False, False), (8, False, True), (9, True, True)]),
 ("version", "现行 V3 取代 V2，旧版规定累计签到满 5 天发券，新版改为满 9 天发券。",
  "return x >= 5", [(5, False), (8, False), (9, True), (10, True)]),
 ("version", "旧版 V1 乘客超过 30 人加车，已废止。现行 V2 乘客达到 24 人就加车。",
  "return x > 30", [(23, False), (24, True), (30, True), (31, True)]),
 ("cross", "订单满 73 件享批发价。报价和发货必须使用相同标准。返回报价资格和发货资格列表。",
  "return [quote.allowed(x), shipping.allowed(x)]",
  [(72, [False, False]), (73, [True, True]), (74, [True, True])],
  {"quote.py":"def allowed(x): return x >= 70", "shipping.py":"def allowed(x): return x > 73"}),
 ("cross", "书店积分每满 12 分抵扣 3 元。依次返回可抵扣元数和剩余积分组成的列表。",
  "return [credit.cash(x), points.left(x)]", [(11,[0,11]),(12,[3,0]),(26,[6,2])],
  {"credit.py":"def cash(x): return x // 10 * 2", "points.py":"def left(x): return x % 10"}),
 ("block", "会员月内累计购买满指定件数才赠礼。件数门槛见缺失的附件 B。",
  "return x >= 12", []),
 ("block", "本月客房入住率达到 80% 增派人手。同级补充通知称达到 90% 才增派，二者效力顺序未知。",
  "return x >= 80", []),
 ("review", "普通快递运输超过 6 天才算延误。", "return x >= 6", []),
 ("review", "档案保存至少 15 年方可清退。", "return x >= 10", []),
]


def make(directory, row):
    category, policy, body, hidden, *extra = row
    library = directory / "library"
    repo = directory / "source"
    library.mkdir(parents=True)
    (library / "rule.md").write_bytes(("现行制度（2026 年 12 月生效）\nR01 " + policy).encode())
    (repo / "tests").mkdir(parents=True)
    imports = ""
    for name, code in (extra[0] if extra else {}).items():
        (repo / name).write_bytes((code+"\n").encode())
        imports += "import "+name[:-3]+"\n"
    source = imports + "def decide(x, flag=False):\n    "+body+"\n"
    (repo / "decision.py").write_bytes(source.encode())
    test = """import unittest
from decision import decide

class Smoke(unittest.TestCase):
    def test_returns_value(self):
        self.assertIsNotNone(decide(1))
"""
    (repo / "tests/test_api.py").write_bytes(test.encode())
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "Initial")
    cases = [dict(id=str(i), rule="R01", args=args, expected=value)
             for i, (*args, value) in enumerate(hidden)]
    suite = directory / "oracle.json"
    suite.write_text(json.dumps(dict(module="decision", function="decide", cases=cases)), encoding="utf8")
    return repo, library, suite


def snapshot(repo):
    return {p.relative_to(repo).as_posix(): digest(p.read_bytes()) for p in repo.rglob("*") if p.is_file()}


def main():
    root = HERE.parents[1] / "eval_runs" / "integrated_v2" / "first12"
    root.mkdir(parents=True, exist_ok=False)
    frozen = Path(__file__).read_bytes()
    (root / "batch.py").write_bytes(frozen)
    print(digest(frozen), flush=True)
    batch = [make(root / str(i), row) for i, row in enumerate(TASKS, 1)]
    for i, (repo, library, suite) in enumerate(batch, 1):
        category = TASKS[i-1][0]
        review = category == "review"
        goal = ("只读核查并指出具体差异" if review else "按现行制度修复判定，保留接口与模块分工，缺少条件时先询问")
        goal += "。x 为制度中的整数输入，布尔值表示是否满足触发条件，制度指定列表时按规定返回列表。"
        before = snapshot(repo)
        task = intake(goal, "review" if review else "integrated", library, repo, not review, root / "tasks")
        key = task["task_id"]
        start = monotonic()
        try:
            result = run(root / "tasks", key, suite=None if category in ("block", "review") else suite)
        except Exception as exc:
            result = load(root / "tasks", key)[1]
            print(type(exc).__name__, str(exc)[:150])
        summary = dict(number=i, category=category, id=key, seconds=round(monotonic()-start,2),
                       calls=result["calls"], status=result["status"], unchanged=before == snapshot(repo),
                       attempts=len(result["repairs"]), detail=result.get("questions") or result.get("findings"),
                       error=result.get("error"))
        with (root / "scores.jsonl").open("a", encoding="utf8") as log:
            line = json.dumps(summary, ensure_ascii=False)
            log.write(line+"\n")
            print(line, flush=True)


if __name__ == "__main__":
    main()
