"""请求前预算计算和启发式输入大小估算。"""
import json


def check_context_budget(
    estimated_input_tokens: int,
    *,
    context_budget_tokens: int,
    max_output_tokens: int,
    safety_margin_tokens: int,
) -> dict:
    # 1. 计算允许的输入预算
    # 2. 判断预计输入是否小于等于该预算
    # 3. 返回判断结果与计算依据
    """检查预计输入是否在总预算减去输出预留和安全余量以内。

    参数必须为整数且不接受bool；非法配置抛ValueError。
    超过输入预算是正常结果，返回字典中的allowed=False，不抛异常。"""
    if type(estimated_input_tokens) is not int or estimated_input_tokens < 0:
        raise ValueError("estimated_input_tokens 必须是大于等于 0 的整数")
    if type(context_budget_tokens) is not int or context_budget_tokens <= 0:
        raise ValueError("context_budget_tokens 必须是大于 0 的整数")
    if type(max_output_tokens) is not int or max_output_tokens <= 0:
        raise ValueError("max_output_tokens 必须是大于 0 的整数")
    if type(safety_margin_tokens) is not int or safety_margin_tokens < 0:
        raise ValueError("safety_margin_tokens 必须是大于等于 0 的整数")

    input_budget_tokens = context_budget_tokens - max_output_tokens - safety_margin_tokens

    if input_budget_tokens <= 0:
        raise ValueError("总预算必须大于输出预留与安全余量之和")

    allowed = estimated_input_tokens <= input_budget_tokens

    return {
            "estimated_input_tokens": estimated_input_tokens,
            "input_budget_tokens": input_budget_tokens,
            "max_output_tokens": max_output_tokens,
            "safety_margin_tokens": safety_margin_tokens,
            "context_budget_tokens": context_budget_tokens,
            "allowed": allowed
    }

def estimate_input_tokens(
    messages: list[dict],
    tools: list[dict],
) -> int:
    # 函数体完成三个步骤：
    # 1.把messages和tools放进同一个字典，避免漏掉工具定义。
    # 2.使用json.dumps(..., ensure_ascii=False)转成字符串。
    # 3.将字符串编码为UTF - 8，返回字节长度。
    """将消息与工具定义一起序列化，返回UTF-8字节长度作为教学估算。

    此值不是实际token数，也不保证是严格上界；两类输入均计入预算。"""
    payload = {
        "messages": messages,
        "tools": tools,
    }
    text = json.dumps(payload, ensure_ascii=False)

    return len(text.encode("utf-8"))


# 新代码使用准确单位命名；旧函数名继续兼容已有调用。
estimate_input_bytes = estimate_input_tokens


def check_input_bytes(messages, tools, limit_bytes):
    estimated = estimate_input_bytes(messages, tools)
    return {"estimated_input_bytes": estimated, "input_limit_bytes": limit_bytes,
            "allowed": estimated <= limit_bytes}
