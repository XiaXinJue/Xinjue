from pathlib import Path
from unittest.mock import patch

from src.xinjue.application.service import AgentService
from src.xinjue.core import agent
from src.xinjue.core.context_policy import ContextPolicy
from tests.test_adaptive_reading import tool_response
from tests.test_session_memory import response


def main():
    """生成一轮离线演示会话，使用真实 read_file 和固定模型答复。"""
    root = Path(__file__).resolve().parent
    service = AgentService(data_root=root / "data/demo", library_root=root / "workspace",
                           context_policy=ContextPolicy())
    try:
        service.open_session()
        replies = [tool_response("read_file", {"path": "退款说明.md"}, 1),
                   response("保证金在验收合格之日起 **九个工作日内** 退回。")]
        with patch.object(agent, "chat", side_effect=replies):
            result = service.execute_turn("验收合格后，保证金最迟什么时候退回？", mode="work")
        if result.status != "completed" or not service.conversation_history(service.session)[-1]["reads"]:
            raise RuntimeError("演示会话缺少已完成的答复或回读记录")
    finally:
        service.close()


if __name__ == "__main__":
    main()
