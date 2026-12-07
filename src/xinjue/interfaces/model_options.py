"""Shared model and context options for local workspace entry points."""
from dataclasses import replace
import os

from ..application.service import DEFAULT_POLICY, DEFAULT_TASK_POLICY
from ..models.profile import ModelProfile, identify_provider
from ..models.token_count import TokenCounter


def check_startup_tokenizer(parser, profile, policy):
    if policy.token_mode:
        try:
            TokenCounter(profile)
        except Exception as exc:
            # The native tokenizer loader also raises plain Exception for invalid JSON.
            parser.error(f'无法加载分词器 {profile.tokenizer}：{exc}')


def add_model_arguments(parser):
    parser.add_argument("--input-budget-bytes", type=int, help="旧字节预算兼容模式；不推荐，仅用于旧评估回放")
    parser.add_argument('--model', default=os.getenv('XINJUE_MODEL', 'deepseek-flash'))
    parser.add_argument('--base-url', default=os.getenv('XINJUE_BASE_URL', 'https://api.deepseek.com'))
    parser.add_argument('--provider', choices=('auto', 'deepseek', 'openai', 'custom'), default=os.getenv('XINJUE_PROVIDER', 'auto'))
    parser.add_argument('--context-tokens', type=int, default=os.getenv('XINJUE_CONTEXT_TOKENS'), help='模型总窗口；更换未知模型必须显式配置')
    parser.add_argument('--input-budget-tokens', type=int, help='可选输入成本上限；默认使用模型容量减输出及安全预留')
    parser.add_argument('--context-warn-percent', type=int, default=70)
    parser.add_argument('--context-compress-percent', type=int, default=80)
    parser.add_argument('--context-recover-percent', type=int, default=90)
    parser.add_argument('--context-goal-percent', type=int, default=60)
    parser.add_argument('--context-retain-percent', type=int, default=16, help='近期完整交互保留预算占有效输入预算的比例')
    parser.add_argument('--context-retain-tokens', type=int, help='近期保留绝对token预算，优先于比例')
    parser.add_argument('--tokenizer', default=os.getenv('XINJUE_TOKENIZER', ''), help='本地tokenizer.json，或tiktoken:model:模型名 / tiktoken:编码名')
    parser.add_argument('--api-key-env', default=os.getenv('XINJUE_API_KEY_ENV', ''), help='密钥环境变量名，不是密钥值')
    parser.add_argument("--max-output-tokens", type=int, default=DEFAULT_POLICY.output_tokens, help="主模型输出 token 上限")
    parser.add_argument("--max-model-calls", type=int, default=DEFAULT_TASK_POLICY.max_model_calls, help="每任务主模型调用上限，默认24；复核与摘要单独计数")


def model_settings(args):
    known = identify_provider(args.base_url) == 'deepseek' and args.model in ('deepseek-flash', 'deepseek-v4-pro', 'deepseek-v4-flash')
    if args.context_tokens is None and not known:
        raise ValueError('更换模型必须设置 --context-tokens')
    profile = ModelProfile(args.model, args.base_url, args.provider, args.context_tokens if args.context_tokens is not None else 1_000_000,
                           args.tokenizer, args.api_key_env)
    policy = replace(DEFAULT_POLICY, input_limit_bytes=args.input_budget_bytes if args.input_budget_bytes is not None else DEFAULT_POLICY.input_limit_bytes,
                     token_mode=args.input_budget_bytes is None, input_tokens=args.input_budget_tokens,
                     warn_percent=args.context_warn_percent, compress_percent=args.context_compress_percent,
                     recover_percent=args.context_recover_percent, compact_goal_percent=args.context_goal_percent,
                     retain_percent=args.context_retain_percent, retain_tokens=args.context_retain_tokens,
                     output_tokens=args.max_output_tokens)
    if policy.token_mode and profile.context_tokens <= policy.output_tokens + policy.safety_tokens + policy.headroom_tokens:
        raise ValueError('上下文容量不足以容纳输出、安全余量及工作预留')
    task = replace(DEFAULT_TASK_POLICY, max_model_calls=args.max_model_calls)
    return profile, policy, task
