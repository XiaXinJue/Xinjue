"""双操作数算术工具。"""
import operator

OPERATIONS = {'add': ('+', operator.add), 'subtract': ('−', operator.sub),
              'multiply': ('×', operator.mul), 'divide': ('÷', operator.truediv)}
CALCULATOR_TOOL = {
    "type": "function",
    "function": {
        "name": "calculate",
        "description": (
            "需要复算两个数字的加减乘除时使用。"
            "例如 259 打八五折，可调用 multiply，a=259，b=0.85。"
            "成功返回 ok=true 和 result；"
            "失败返回 ok=false 和 error。"
            "不支持执行代码或单位换算。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": list(OPERATIONS),
                    "description": "按 a 运算 b 的顺序计算。",
                },
                "a": {
                    "type": "number",
                    "description": "第一个数字。",
                },
                "b": {
                    "type": "number",
                    "description": "第二个数字。",
                },
            },
            "required": ["operation", "a", "b"],
            "additionalProperties": False,
        },
    },
}


def calculate(operation: str, a: float, b: float) -> dict:
    if operation not in OPERATIONS:
        raise ValueError("未知运算")

    if any(type(value) not in (int, float) for value in (a, b)):
        raise ValueError("a 和 b 必须是数字")

    if operation == 'divide' and b == 0:
        raise ValueError("除数不能为零")
    result = OPERATIONS[operation][1](a, b)

    return {"ok": True, "result": result}
