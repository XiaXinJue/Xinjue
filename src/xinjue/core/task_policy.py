"""任务执行额度；与单次请求上下文预算分开配置。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskPolicy:
    max_model_calls: int = 24

    def __post_init__(self):
        if type(self.max_model_calls) is not int or self.max_model_calls < 1:
            raise ValueError("max_model_calls 必须是正整数")


DEFAULT_TASK_POLICY = TaskPolicy()
