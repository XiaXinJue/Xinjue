"""统一模型窗口预算。字节仅在显式旧兼容模式中控制窗口。"""
import math
from .context_budget import check_input_bytes


class ContextWindow:
    def __init__(self, policy, counter=None, capacity=None):
        self.policy, self.counter = policy, counter
        self.capacity = capacity
        self.observed_overhead = 0

    def check(self, messages, tools, *, target=False, output=None):
        if self.counter is None:
            return check_input_bytes(messages, tools, self.policy.target_bytes if target else self.policy.input_limit_bytes)
        output = self.policy.output_tokens if output is None else output
        limit = self.capacity - output - self.policy.safety_tokens
        if self.policy.input_tokens is not None:
            limit = min(limit, self.policy.input_tokens)
        if target:
            limit -= self.policy.headroom_tokens
        count = self.counter.count(messages, tools)
        reserve = max(math.ceil(count * 0.10), self.observed_overhead)
        ratio = (count + reserve) / max(1, limit)
        return {'allowed': count + reserve <= limit, 'preflight_tokens': count,
                'budgeted_input_tokens': count + reserve, 'occupancy': ratio,
                'template_reserve_tokens': reserve, 'input_limit_tokens': max(0, limit),
                'context_capacity_tokens': self.capacity, 'output_reserved_tokens': output,
                'count_method': 'tokenizer_serialized_request', 'server_exact': False}

    def observe(self, usage, preflight):
        usage = usage or {}
        hit = usage.get('prompt_cache_hit_tokens', (usage.get('prompt_tokens_details') or {}).get('cached_tokens'))
        actual = (usage or {}).get('prompt_tokens')
        cache = {'cache_hit_tokens': hit if type(hit) is int and hit >= 0 else None,
                 'cache_hit_ratio': hit / actual if type(hit) is int and type(actual) is int and 0 <= hit <= actual and actual > 0 else None}
        if type(actual) is int and actual >= 0 and preflight is not None:
            self.observed_overhead = max(self.observed_overhead, actual - preflight)
            return {'actual_input_tokens': actual, 'preflight_tokens': preflight,
                    'difference_tokens': actual - preflight, **cache}
        return {'actual_input_tokens': actual if type(actual) is int else None, **cache}
