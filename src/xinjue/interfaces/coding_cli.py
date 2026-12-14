"""Manage coding workspaces without starting a model session."""
import argparse
import json
import sys
from pathlib import Path

from ..application.coding_workspace import create_workspace, inspect_workspace


def main(argv):
    parser = argparse.ArgumentParser(prog="xinjue coding", description="管理独立的编码任务工作区")
    parser.add_argument("--task-root", type=Path, default=Path.home() / ".xinjue" / "coding-tasks",
                        help="持久任务目录，默认 ~/.xinjue/coding-tasks")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="从指定提交创建工作区")
    create.add_argument("repository", type=Path)
    create.add_argument("--base", default="HEAD")
    show = commands.add_parser("show", help="查看任务目录、已跟踪差异及未跟踪文件名")
    show.add_argument("task_id")
    tool = commands.add_parser("tool", help="查看编码工具声明，或从标准输入读取 JSON 参数并执行一次")
    tool.add_argument("task_id")
    tool.add_argument("name", nargs="?")
    repair = commands.add_parser("repair", help="根据任务要求调用模型编辑代码并复测")
    repair.add_argument("task_id")
    repair.add_argument("request")
    repair.add_argument("--max-calls", type=int, default=16)
    for command, description in (("status", "查看进度和修复历史"), ("stop", "请求停止当前修复"),
                                 ("result", "读取保存的交付记录和完整补丁")):
        view = commands.add_parser(command, help=description)
        view.add_argument("task_id")
        if command == "result":
            view.add_argument("--repair-id", help="查看指定历史运行，默认最新一次")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            record = create_workspace(args.repository, args.base, args.task_root)
        elif args.command == "show":
            record = inspect_workspace(args.task_id, args.task_root)
        elif args.command == "repair":
            from ..application.coding_repair import run_repair
            record = run_repair(args.task_id, args.task_root, args.request, max_calls=args.max_calls)
        elif args.command in ("status", "stop", "result"):
            from ..application.coding_delivery import repair_report
            record = repair_report(args.task_id, args.task_root, stop=args.command == "stop",
                                   include_diff=args.command == "result", repair_id=getattr(args, "repair_id", None))
        else:
            from ..application.coding_tools import coding_registry
            from ..tools.registry import execute_tool, get_tool_definitions
            registry = coding_registry(args.task_id, args.task_root)
            record = (get_tool_definitions(registry) if args.name is None
                      else execute_tool(args.name, sys.stdin.read(), registry=registry))
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(record, indent=2, ensure_ascii=False))
    if isinstance(record, dict) and record.get("ok") is False:
        parser.exit(1)
