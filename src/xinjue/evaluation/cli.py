"""评估界面入口：复用CLI公开参数，隔离评估数据，不再使用mock改生产行为。"""
import argparse
import re

from ..interfaces.cli import main as run_cli
from ..paths import PROJECT_ROOT


def main(argv=None):
    """解析批次名，将其余参数交给CLI；每次重测应使用新批次。"""
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("--batch", required=True)
    args, remaining = parser.parse_known_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", args.batch):
        parser.error("批次名仅支持字母、数字、下划线和短横线")
    run_cli(remaining, session_root=PROJECT_ROOT / "eval_sessions" / "baseline_v1" / args.batch,
            runs_root=PROJECT_ROOT / "eval_runs" / "baseline_v1" / args.batch,
            output_root=PROJECT_ROOT / "eval_outputs" / "baseline_v1" / args.batch)
