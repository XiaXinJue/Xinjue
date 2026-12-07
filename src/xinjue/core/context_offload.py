"""可回读资料的确定性裁剪；原始响应和结果由 Trace 单独保存。"""
import copy
import json


def encoded(value):
    return json.dumps(value, ensure_ascii=False)


def size(value):
    return len(encoded(value).encode("utf-8"))


def read_view(result, limit):
    """逐行缩短读取结果，保留来源及正确续读位置，不生成事实摘要。"""
    if not result.get("ok") or not all(k in result for k in ("path", "sha256", "start_line", "end_line", "content")):
        return result
    if size(result) <= limit:
        return result
    view = copy.deepcopy(result)
    if "full_document" in view:
        view["full_document"] = False
    lines = view["content"].splitlines()
    view["context_truncated"] = True
    view["note"] = "本次仅返回部分正文；未返回部分不是已读取证据，请按 next_start_line 回读并核对 sha256。"
    while True:
        view["content"] = "\n".join(lines)
        view["end_line"] = view["start_line"] + len(lines) - 1
        view["has_more"] = True
        view["next_start_line"] = view["end_line"] + 1
        if size(view) <= limit or not lines:
            return view
        lines.pop()


def compact_processed(messages):
    """只卸载已有后续 assistant 响应的 read_file 正文，以及已成功保存的报告正文。"""
    candidate = copy.deepcopy(messages)
    last_assistant = max((i for i, m in enumerate(candidate) if m.get("role") == "assistant"), default=-1)
    calls = {}
    changes = []
    for index, message in enumerate(candidate):
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                calls[call.get("id")] = call
        if message.get("role") != "tool":
            continue
        call = calls.get(message.get("tool_call_id"))
        if not call:
            continue
        try:
            result = json.loads(message["content"])
            arguments = json.loads(call["function"]["arguments"])
        except (ValueError, TypeError, KeyError):
            continue
        if not isinstance(result, dict) or not isinstance(arguments, dict) or not result.get("ok"):
            continue
        name = call["function"]["name"]
        if name in ("read_file", "read_document") and index < last_assistant and result.get("content") and result.get("sha256"):
            view = {k: result[k] for k in ("ok", "path", "start_line", "end_line", "sha256", "total_lines") if k in result}
            view["offloaded"] = True
            view["note"] = "这条工具返回视图先前已提供给模型，正文现在因预算从历史卸载，不表示工具失败或从未读取；不能仅据定位记录引用具体事实。需使用 read_file 回读，核对 sha256；原始结果保留在事件日志。"
            if size(view) < len(message["content"].encode("utf-8")):
                message["content"] = encoded(view)
                changes.append({"tool_call_id": message["tool_call_id"], "kind": "read_body"})
        if name == "save_report" and result.get("path") and isinstance(arguments.get("content"), str):
            replacement = "[先前生成的报告已成功保存；这里只因预算省略历史正文，不代表报告为空或未核验占位。文件位置见成功工具结果，原始调用保留在日志。此记录不可用于重放。]"
            if len(arguments["content"].encode("utf-8")) > len(replacement.encode("utf-8")):
                arguments["content"] = replacement
                call["function"]["arguments"] = encoded(arguments)
                changes.append({"tool_call_id": message["tool_call_id"], "kind": "saved_report"})
    return candidate, changes


def limit_batch(messages, start, byte_limit):
    """缩短本批可回读正文。元数据或非读取结果过大时返回 false，调用方必须停止。"""
    candidates = [m for m in messages[start:] if m.get("role") == "tool"]
    calls = {c["id"]: c["function"] for m in messages[start:] for c in m.get("tool_calls", [])}
    results = []
    for message in candidates:
        try:
            result = json.loads(message["content"])
        except (ValueError, TypeError):
            continue
        function = calls.get(message["tool_call_id"], {})
        if isinstance(result, dict) and function.get("name") in ("read_file", "read_document", "list_files", "search_documents"):
            results.append((message, result))
    def total():
        return sum(len(m["content"].encode("utf-8")) for m in candidates)
    changed = []
    for message, result in sorted(results, key=lambda pair: size(pair[1]), reverse=True):
        if total() <= byte_limit:
            break
        available = max(0, byte_limit - total() + len(message["content"].encode("utf-8")))
        function = calls[message["tool_call_id"]]
        if function["name"] in ("read_file", "read_document"):
            view = read_view(result, available)
        else:
            view = copy.deepcopy(result)
            key = "entries" if function["name"] == "list_files" else "matches"
            items = view.get(key)
            if not isinstance(items, list) or not items:
                continue
            try:
                offset = json.loads(function["arguments"]).get("offset", 0)
            except (ValueError, TypeError, AttributeError):
                continue
            if type(offset) is not int:
                continue
            view["context_truncated"] = True
            while items and size(view) > available:
                items.pop()
                view["has_more"] = True
                view["next_offset"] = offset + len(items)

        if view != result:
            message["content"] = encoded(view)
            changed.append(message["tool_call_id"])
    return total() <= byte_limit, changed, total()
