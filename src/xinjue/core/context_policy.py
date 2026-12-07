"""默认 token 窗口策略；字节字段保留作工具传输限额及旧评估兼容。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class ContextPolicy:
    input_limit_bytes: int = 32768
    headroom_bytes: int = 4096
    tool_batch_bytes: int = 6000
    summary_input_bytes: int = 65536
    output_tokens: int = 2048
    summary_output_tokens: int = 1024
    max_compressions: int = 2
    token_mode: bool = False
    input_tokens: int | None = None
    safety_tokens: int = 4096
    headroom_tokens: int = 8192
    progressive_tools: bool = False
    recovery_enabled: bool = False
    max_recoveries: int = 2
    warn_percent: int = 70
    compress_percent: int = 80
    recover_percent: int = 90
    compact_goal_percent: int = 60
    retain_percent: int = 16
    retain_tokens: int | None = None

    def __post_init__(self):
        for name, value in vars(self).items():
            if name in ('token_mode', 'progressive_tools', 'recovery_enabled'):
                if type(value) is not bool:
                    raise ValueError(f'{name} 必须为布尔值')
                continue
            if name in ('input_tokens', 'retain_tokens') and value is None:
                continue
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} 必须为正整数")
        if self.headroom_bytes >= self.input_limit_bytes:
            raise ValueError("headroom_bytes 必须小于输入上限")
        if not 0 < self.compact_goal_percent < self.warn_percent < self.compress_percent < self.recover_percent < 100:
            raise ValueError('阈值必须满足 0 < 压缩目标 < 提醒 < 压缩 < 恢复 < 100')
        if self.retain_percent >= self.compress_percent:
            raise ValueError('近期保留比例必须小于压缩触发比例')

    @property
    def target_bytes(self):
        return self.input_limit_bytes - self.headroom_bytes


DEFAULT_POLICY = ContextPolicy(output_tokens=4096, token_mode=True, progressive_tools=True,
                               recovery_enabled=True, tool_batch_bytes=48000,
                               summary_output_tokens=4096)
