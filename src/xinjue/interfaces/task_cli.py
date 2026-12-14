import argparse
import json
from pathlib import Path

from ..application import orchestrator as flow


def main(argv):
    parser = argparse.ArgumentParser(prog="xinjue task")
    parser.add_argument("--root", type=Path, default=flow.ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("goal")
    create.add_argument("--mode", choices=("auto", *flow.MODES), default="auto")
    create.add_argument("--generate", action="store_true", help="根据规则生成自验用例")
    create.add_argument("--library", type=Path)
    create.add_argument("--repo", type=Path)
    create.add_argument("--edit", action="store_true", help="授权修改受信任仓库的独立副本并运行测试")
    for command in ("run", "resume", "answer", "status", "stop"):
        action = commands.add_parser(command)
        action.add_argument("task_id")
        if command == "answer":
            action.add_argument("decision", nargs=2, metavar=("RULE", "TEXT"))
        if command in ("run", "resume"):
            action.add_argument("--suite", type=Path)
            action.add_argument("--extract-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            result = flow.intake(args.goal, args.mode, args.library, args.repo, args.edit, args.root, generate=args.generate)
        else:
            if args.command in ("status", "stop"):
                result = flow.status(args.root, args.task_id, args.command == "stop")
            else:
                result = flow.run(args.root, args.task_id, answer=getattr(args, "decision", None),
                                  suite=getattr(args, "suite", None), resume=args.command == "resume",
                                  extract_only=getattr(args, "extract_only", False))
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
