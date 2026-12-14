"""Evidence from bounded, complete library reads."""
from pathlib import Path
import re

from ..knowledge.documents import snapshot


def paths(directory):
    root = Path(directory)
    for path in sorted(root.rglob("*")):
        if path.suffix.lower() in (".md", ".txt") and path.is_file():
            yield path.relative_to(root).as_posix()


def fingerprints(directory):
    from hashlib import file_digest
    from ..knowledge.files import resolve_path
    versions = {}
    for name in paths(directory):
        with resolve_path(Path(directory), name).open("rb") as stream:
            versions[name] = file_digest(stream, "sha256").hexdigest()
    return versions


def evidence(task):
    from ..knowledge.documents import line_range
    root = Path(task["library"])
    data = {}
    if task.get("investigation"):
        for ref in task["investigation"]["reads"]:
            name, start, end = ref["path"], ref["start_line"], ref["end_line"]
            lines, _, stats = line_range(root, name, start, end)
            if stats["sha256"] != ref["sha256"]:
                raise ValueError("回读后资料已改变")
            doc = data.setdefault(name, dict(sha256=stats["sha256"], lines={}))
            doc["lines"].update(enumerate(lines, start))
    else:
        for name in paths(root):
            lines, fingerprint = snapshot(root, name)
            data[name] = dict(sha256=fingerprint, lines=dict(enumerate(lines, 1)))
    if not data or len(str(data)) > 120000:
        raise ValueError("未取得可用的原文片段或回读范围过大，请缩小资料范围")
    return data


def documents(directory):
    return evidence(dict(library=directory))


def investigate(task, directory):
    from .service import AgentService
    from ..core.task_policy import TaskPolicy
    from ..models.profile import current_profile
    from .orchestrator import save
    remaining = min(12, 32-task["calls"])
    checkpoint = {}

    def observe(event):
        if event["event"] == "model_request":
            task["calls"] += 1
            save(directory, task)
        elif event["event"] == "investigation_checkpoint":
            checkpoint.update(event["data"])

    task["status"] = "investigating"
    save(directory, task)
    service = AgentService(library_root=Path(task["library"]), data_root=directory / "data",
                           task_policy=TaskPolicy(remaining), on_event=observe,
                           model_profile=current_profile(), review_reports=False)
    try:
        service.open_session()
        turn = service.execute_turn("只调查资料，不修改代码或写报告。查证下列需求的规则、版本、例外及冲突，"
                                    "回读关键原文并标明行号。需求为 " + task["goal"], mode="work")
        if turn.status != "completed" or not checkpoint.get("reads"):
            raise ValueError(f"资料调查未取得完整回读记录（{turn.status}），请缩小范围或重试")
        task["investigation"] = dict(run_id=turn.run_id, session_id=turn.session_id,
                                     reads=checkpoint["reads"], answer=turn.answer)
    finally:
        service.close()


EXTRACT = """从原文提取全部必要规则，逐项给出 JSON 对象 {"rules":[{"id":"R01","version":"版本和生效范围",
"subject":"主体","condition":"完整条件含阈值和比较符","unit":"单位","exception":"例外或无",
"expected":"预期行为","path":"原文路径","start":1,"end":2,"depends":[],"question":""}]}。
仅使用 R 加两位数字编号，严格沿用原文编号，每个编号只出现一次。同一条款的所有分支写在同一项中，禁止拆分或重编号。版本说明合入各条，不单独编号。无编号时按顺序 R01 起。起止行包含版本依据。缺页、冲突、缺少决定性条件时，
保留该规则，未知字段写未知，在 question 写能解锁的具体问题，禁止自行假设。用户裁决仅适用于指定规则。decisions 是用户最终裁决，其优先级高于缺页和冲突。裁决足以决定行为时必须清空 question，不再索取附件，没有金额限制时 unit 写不适用。仍有实质缺口才追问。"""


def validate(rows, docs, answers):
    rules = {}
    for item in rows:
        key = item["id"]
        if not re.fullmatch(r"R[0-9]+", key) or key in rules:
            raise ValueError("需要唯一规则编号")
        source = docs.get(item["path"])
        start, end = item["start"], item["end"]
        if not source or type(start) != int or type(end) != int or (not 1 <= start <= end or end-start >= len(source["lines"]) or any(
                i not in source["lines"] for i in range(start, end+1))):
            raise ValueError(f"{key} 出处无效")
        fields = ("version", "subject", "condition", "unit", "exception", "expected")
        missing = [f for f in fields if not isinstance(item.get(f), str)
                   or item[f].strip() in ("", "未知", "待确认", "未明确")]
        question = item.get("question", "").strip()
        if missing and not question:
            question = "请明确 " + "、".join(missing)
        rules[key] = dict(item, sha256=source["sha256"], question=question,
                          quote="\n".join(source["lines"][i] for i in range(start, end+1)),
                          decision=answers.get(key))
    if not rules or any(set(r.get("depends", [])) - rules.keys() for r in rules.values()):
        raise ValueError("规则为空或依赖缺失")
    return rules


def affected(rules, changed):
    keys = set(changed)
    while True:
        more = {k for k, r in rules.items() if keys.intersection(r.get("depends", []))}
        if more <= keys:
            return keys
        keys.update(more)


def extract(task, ask, directory=None):
    versions = fingerprints(task["library"])
    if versions != task.get("versions"):
        task.pop("investigation", None)
    if directory and not task.get("investigation") and sum(
            (Path(task["library"]) / name).stat().st_size for name in versions) > 50000:
        investigate(task, directory)
    docs = evidence(task)
    if any(versions.get(k) != doc["sha256"] for k, doc in docs.items()):
        raise ValueError("资料已改变，请重新查证")
    old = task.get("rules", {})
    answers = task.get("answers", {})
    anchors = {}
    for name, doc in docs.items():
        for number, line in doc["lines"].items():
            match = re.match(r"^\s*(?:[-*#]+\s*)?(R[0-9]+)(?![0-9])", line)
            if match:
                anchors.setdefault(match[1], []).append((name, number))
    required = sorted(anchors)
    result = ask(EXTRACT, dict(goal=task["goal"], documents=docs, decisions=answers, required=required))
    for attempt in range(2):
        try:
            rules = validate(result["rules"], docs, answers)
            if anchors and anchors.keys() != rules.keys():
                raise ValueError("逐条沿用原文编号，同一编号下的所有条件合并，禁止新增、遗漏或改号")
            for key, positions in anchors.items():
                row = rules[key]
                if not any(row["path"] == name and row["start"] <= n <= row["end"] for name, n in positions):
                    raise ValueError(f"{key} 的出处必须覆盖该条款原文")

            break
        except (KeyError, TypeError, ValueError) as exc:
            if attempt:
                raise
            result = ask(EXTRACT, dict(goal=task["goal"], documents=docs, decisions=answers,
                                      correction=str(exc), required=sorted(required)))
    if old:
        changed = {k for k, r in old.items() if versions.get(r["path"]) != r["sha256"]
                   or answers.get(k) != r["decision"]}
        if not old.keys() <= rules.keys():
            raise ValueError("重新查证遗漏已有规则，请复核")
        if versions.keys() == task["versions"].keys():
            for key in old.keys() - affected(old, changed):
                rules[key] = old[key]
    task.update(rules=rules, versions=versions,
                questions={k: r["question"] for k, r in rules.items() if r["question"]})
    task["status"] = "clarify" if task["questions"] else "located_pending"
