"""按 token 预算选连续近期交互，永不拆开工具调用与结果。"""


def retained_group_count(groups, window):
    if not window or not window.counter:
        return min(2, len(groups))  # 旧字节回放兼容。
    limit = window.policy.retain_tokens
    if limit is None:
        limit = max(1, window.check([], [])['input_limit_tokens'] * window.policy.retain_percent // 100)
    used, count = 0, 0
    overhead = window.counter.count([], [])
    for group in reversed(groups):
        cost = max(1, window.counter.count(group, []) - overhead)
        if count and used + cost > limit:
            break
        # 最后一个完整组不可再拆，超额时由后续整体预算检查决定是否降级。
        used += cost
        count += 1
        if used >= limit:
            break
    return count
