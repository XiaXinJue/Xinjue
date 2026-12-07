"""模型凭据配置入口；密钥不应进入源码或日志。"""
import os


def get_api_key() -> str:
    """从既有配置读取API密钥供模型客户端使用；不得将返回值写入日志。"""
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()

    if not api_key:
        raise ValueError("请先设置环境变量 DEEPSEEK_API_KEY")

    return api_key

