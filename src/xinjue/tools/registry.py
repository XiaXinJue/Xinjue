"""工具注册、参数解析和错误转换。"""
import json
from functools import partial
from pathlib import Path
from typing import Protocol
from ..paths import PROJECT_ROOT
from .documents import SEARCH_TOOL, SAVE_TOOL, save_report

from .list_files import LIST_FILES_TOOL, list_files
from .calculator import CALCULATOR_TOOL, calculate
from .read_file import READ_FILE_TOOL, read_file
from .reading import INSPECT_TOOL, READ_DOCUMENT_TOOL, inspect_documents, read_document
from ..knowledge.retrieval import DocumentRetriever, KeywordRetriever
from ..knowledge.reading import list_with_scale

TOOLS = {
    "inspect_documents": {"definition": INSPECT_TOOL, "handler": partial(inspect_documents, PROJECT_ROOT / "workspace"), "bounded": True},
    "read_document": {"definition": READ_DOCUMENT_TOOL, "handler": partial(read_document, PROJECT_ROOT / "workspace"), "bounded": True},
    "search_documents": {"definition": SEARCH_TOOL, "handler": partial(KeywordRetriever().search, PROJECT_ROOT / "workspace")},
    "save_report": {"definition": SAVE_TOOL, "handler": partial(save_report, PROJECT_ROOT / "workspace", PROJECT_ROOT / "outputs"), "runtime_context": True},
    "list_files": {"definition": LIST_FILES_TOOL, "handler": list_files, "bounded": True},
    CALCULATOR_TOOL["function"]["name"]: {
        "definition": CALCULATOR_TOOL,
        "handler": calculate,
    },
    READ_FILE_TOOL["function"]["name"]: {
        "definition": READ_FILE_TOOL,
        "handler": read_file,
    },
}


def get_tool_definitions(registry=None) -> list[dict]:
    """返回显式注册工具的模型声明，不执行工具。"""
    return [
        tool["definition"]
        for tool in (TOOLS if registry is None else registry).values()
    ]


class SandboxExecutor(Protocol):
    """由服务端为指定工具注册的隔离执行器，仅接收工具名、JSON 参数和结果预算。"""

    def execute(self, name: str, arguments: dict, *, result_budget_bytes: int | None) -> dict: ...


def execute_tool(name: str, arguments_json: str, *, registry=None, result_budget_bytes=None, runtime_context=None) -> dict:
    """按名称解析JSON参数并执行工具，将未知工具、类型或参数错误转成ok=false。"""
    tool = (TOOLS if registry is None else registry).get(name)

    if tool is None:
        return {
            "ok": False,
            "error": f"未知工具：{name}",
        }

    try:
        arguments = json.loads(arguments_json)

        if not isinstance(arguments, dict):
            raise ValueError("工具参数必须是 JSON 对象")

        allowed = tool["definition"]["function"]["parameters"]["properties"]
        if set(arguments) - set(allowed):
            raise ValueError("工具参数包含未声明字段")
        # 注册项包含 sandbox_executor 即要求隔离执行，None 表示执行器尚未配置。
        if "sandbox_executor" in tool:
            executor: SandboxExecutor | None = tool["sandbox_executor"]
            if executor is None:
                return {"ok": False, "error": "该工具需要沙箱，尚未配置执行器"}
            return executor.execute(name, arguments, result_budget_bytes=result_budget_bytes)
        if tool.get('runtime_context'):
            return tool['handler'](**arguments, runtime_context=runtime_context)
        if tool.get("bounded") and result_budget_bytes is not None:
            return tool["handler"](**arguments, max_result_bytes=result_budget_bytes)
        return tool["handler"](**arguments)

    except (ValueError, TypeError) as exc:
        return {
            "ok": False,
            "error": str(exc),
        }

def create_registry(library_root=None, output_root=None, *, retriever: DocumentRetriever | None = None):
    """绑定每个服务的目录，不修改模块全局变量。"""
    library = Path(library_root or PROJECT_ROOT / "workspace").resolve()
    output = Path(output_root or PROJECT_ROOT / "outputs").resolve()
    if output.is_relative_to(library) or library.is_relative_to(output):
        raise ValueError("资料目录与输出目录必须分离且不能相互包含")
    result = {name: dict(tool) for name, tool in TOOLS.items()}
    result["list_files"]["handler"] = partial(list_with_scale, library)
    result["read_file"]["handler"] = partial(read_file, root=library)
    result["inspect_documents"]["handler"] = partial(inspect_documents, library)
    result["read_document"]["handler"] = partial(read_document, library)
    backend = retriever if retriever is not None else KeywordRetriever()
    result["search_documents"]["handler"] = partial(backend.search, library)
    if getattr(backend,'method',None) in ('cloud_embedding','local_embedding'):
        import copy
        result['search_documents']['definition']=copy.deepcopy(SEARCH_TOOL)
        result['search_documents']['definition']['function']['description']='语义检索本地索引，查询文字发送到配置的云端embedding服务。keywords可填写自然语言概念或近义表达，mode仅支持any；offset/limit翻页。按相似度排名，无命中或排名不能证明不存在、查全。返回path、行号和sha256，必须read_file回读条件与例外。资料变动会要求重建索引。'
    if getattr(backend,'method',None)=='local_embedding':
        result['search_documents']['definition']['function']['description']=result['search_documents']['definition']['function']['description'].replace('查询文字发送到配置的云端embedding服务','查询文字由本地BGE-M3生成向量，不发送到embedding云端')
    if getattr(backend,'method',None)=='hybrid_local':
        import copy
        reader = copy.deepcopy(READ_FILE_TOOL)
        reader['function']['parameters']['properties']['expected_sha256'] = {
            'type': 'string', 'description': '检索结果的文本指纹，提供时校验版本。'}
        result['read_file']['definition'] = reader
        definition = copy.deepcopy(SEARCH_TOOL)
        definition['function']['description'] = ('本地BM25和BGE-M3混合检索。keywords保留完整编号与术语，mode仅支持any。'
            'missing_identifiers列出片段中未核对到的编号或剂量。用read_file传入path、start_line和'
            'expected_sha256（搜索结果的sha256）核对上下文与例外。结果不能证明查全。')
        result['search_documents']['definition'] = definition
    result["save_report"]["handler"] = partial(save_report, library, output)
    return result
