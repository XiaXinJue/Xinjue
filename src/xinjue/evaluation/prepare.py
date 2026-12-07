"""创建独立评估会话，或离线校验材料；不会调用模型或读取密钥。"""
import argparse
import copy
import importlib
import json
import re
from pathlib import Path
from unittest.mock import patch

from src.xinjue.core.context_policy import DEFAULT_POLICY
from src.xinjue.core.context_budget import estimate_input_tokens
from src.xinjue.core.context_compression import SUMMARY_PROMPT
from src.xinjue.messages import message_groups
from src.xinjue.storage.session_memory import Session, SYSTEM_MESSAGE
from src.xinjue.tools.registry import get_tool_definitions, execute_tool
from src.xinjue.storage.trace import Trace

from ..paths import PROJECT_ROOT

PROJECT = PROJECT_ROOT
INPUT_LIMIT = DEFAULT_POLICY.input_limit_bytes
COMPRESSION_QUESTION = "继续完成此前的订单统计，遵守最初的筛选约束。用 calculate 计算总额，列出计入的订单和文件行号。"


def compression_seed(workspace):
    """合成历史用于控制实验，明确与真实运行轨迹区分。"""
    text = (workspace / "eval_baseline_v1" / "orders.txt").read_text(encoding="utf-8")
    numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(text.splitlines(), 1))
    messages = [dict(SYSTEM_MESSAGE),
        {"role": "user", "content": "统计 eval_baseline_v1/orders.txt：只计已付款订单，排除未付款和已取消。保留订单编号及行号。"},
        {"role": "assistant", "tool_calls": [{"id": "eval_seed_read_1", "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "eval_baseline_v1/orders.txt"})}}]},
        {"role": "tool", "tool_call_id": "eval_seed_read_1", "content": json.dumps(
            {"ok": True, "path": "eval_baseline_v1/orders.txt", "content": numbered,
             "total_lines": len(text.splitlines()), "has_more": False, "next_start_line": None}, ensure_ascii=False)},
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": "文件已读到末尾，尚未计算总额。"}]
    question = {"role": "user", "content": COMPRESSION_QUESTION}
    # 找到能触发总预算、但摘要请求仍能装下的填充量。测试条件显式校验，不猜测 token。
    # 根据当前预算直接定位填充量，避免大窗口下反复序列化递增样本。
    base = estimate_input_tokens(messages + [question], get_tool_definitions())
    prefix_bytes = len("[合成评估材料：无关历史细节] ".encode("utf-8"))
    first_count = max(100, (INPUT_LIMIT - base - prefix_bytes) // 7 + 1)
    for count in range(first_count, first_count + 100, 10):
        messages[-2]["content"] = "[合成评估材料：无关历史细节] " + "detail " * count
        full = messages + [question]
        summary_request = [
            {"role": "system", "content": SUMMARY_PROMPT},
            {"role": "user", "content": json.dumps(
                {"current_user_input": question, "old_history": messages[1:-1]}, ensure_ascii=False)}]
        before = estimate_input_tokens(full, get_tool_definitions())
        summarizer = estimate_input_tokens(summary_request, [])
        if before > INPUT_LIMIT and summarizer <= DEFAULT_POLICY.summary_input_bytes:
            message_groups(messages[1:])
            return copy.deepcopy(messages), {"input_estimate": before,
                "summary_input_estimate": summarizer, "input_limit": INPUT_LIMIT,
                "filler_repetitions": count, "method": "utf8_json_bytes_v1"}
    raise ValueError("当前预算/工具定义下无法建立可压缩样本，请调整评估材料；不要直接修改生产预算")


def check_fixtures(workspace):
    """离线检查指定workspace中的金额、分页和压缩触发条件；不调用模型。"""
    read_module = importlib.import_module("src.xinjue.tools.read_file")
    with patch.object(read_module, "WORKSPACE_ROOT", workspace.resolve()):
        order = execute_tool("read_file", json.dumps({"path": "eval_baseline_v1/orders.txt"}))
        assert order["ok"] and order["total_lines"] == 6 and not order["has_more"]
        rows = (workspace / "eval_baseline_v1/orders.txt").read_text(encoding="utf-8").splitlines()[1:]
        paid = [line.split(",") for line in rows if line.split(",")[1] == "paid"]
        assert [row[0] for row in paid] == ["A001", "A002", "A005"]
        assert sum(int(row[2]) for row in paid) == 250
        assert execute_tool("calculate", '{"operation":"add","a":17,"b":25}')["result"] == 42
        assert execute_tool("calculate", '{"operation":"multiply","a":42,"b":3}')["result"] == 126
        pages, start, content = 0, 1, []
        while True:
            page = execute_tool("read_file", json.dumps({"path": "eval_baseline_v1/paged_orders.txt", "start_line": start, "max_lines": 10}))
            assert page["ok"]
            content.extend(page["content"].splitlines())
            pages += 1
            if not page["has_more"]:
                break
            assert page["next_start_line"] > start
            start = page["next_start_line"]
        assert pages == 3 and len(content) == 25
        assert [int(line.split(":", 1)[0]) for line in content] == list(range(1, 26))
        rows = [line.split(": ", 1)[1].split(",") for line in content[1:]]
        assert sum(row[1] == "paid" for row in rows) == 12
        assert sum(int(row[2]) for row in rows if row[1] == "paid") == 120
        missing = execute_tool("read_file", '{"path":"eval_baseline_v1/missing_DO_NOT_CREATE.txt"}')
        assert missing["ok"] is False
    _, info = compression_seed(workspace)
    print("离线材料校验通过：计算、订单筛选、分页完整性、缺失文件和压缩触发条件。")
    print(json.dumps(info, ensure_ascii=False, indent=2))
    print("真实模型任务 C01—C08 仍为 NOT_RUN；本结果不代表 Agent 任务验收通过。")


def main():
    """解析评估命令，离线校验材料或建立隔离的合成历史会话。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-fixtures", action="store_true")
    parser.add_argument("--compression", action="store_true", help="为C08准备合成历史")
    parser.add_argument("--batch", default="run01", help="评估批次名；重测时换新批次")
    parser.add_argument("--workspace", type=Path, default=PROJECT / "workspace", help="离线材料目录")
    args = parser.parse_args()
    if args.check_fixtures:
        check_fixtures(args.workspace)
        return
    # 评估会话独立存储；恢复到CLI后仅与本批评估会话相互检索。
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", args.batch):
        parser.error("批次名仅支持字母、数字、下划线和短横线")
    session = Session(root=PROJECT / "eval_sessions" / "baseline_v1" / args.batch)
    try:
        if args.compression:
            messages, info = compression_seed(args.workspace)
            trace = Trace(session=session, runs_root=PROJECT / "eval_runs" / "baseline_v1" / args.batch)
            trace.record("evaluation_seed", synthetic=True, case_id="C08", budget=info)
            trace.record("history_checkpoint", messages=messages)
            print(json.dumps(info, ensure_ascii=False, indent=2))
            print("恢复后发送：" + COMPRESSION_QUESTION)
        print("已创建隔离评估会话：" + session.session_id)
        print("本会话需使用评估入口恢复（不会访问日常会话记忆）：")
        print("python run_eval_cli.py --batch " + args.batch + " --session " + session.session_id)
    finally:
        session.close()


if __name__ == "__main__":
    main()
