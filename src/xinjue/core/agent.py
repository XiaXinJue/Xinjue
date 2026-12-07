"""Agent主循环：模型调用、状态检查、工具执行和上下文预算。"""
import json
from time import perf_counter

from ..models.openai_chat import chat
from ..tools.registry import get_tool_definitions, execute_tool, TOOLS
from ..tools.investigation import INVESTIGATION_TOOL
from .events import EventRecorder
from .request_context import with_retrieved_context
from .context_compression import compress_history
from .context_budget import estimate_input_bytes, check_input_bytes
from .context_policy import DEFAULT_POLICY
from .context_offload import compact_processed, limit_batch
from .task_policy import DEFAULT_TASK_POLICY
from .investigation import Investigation, invalid_final_reason
from .delivery import ReportDelivery
from .scope_review import is_attribution_question, needs_scope_review, review_request, apply_review
from .context_window import ContextWindow
from .context_recovery import TaskContext, recover_history, release_redundant
from ..models.profile import current_profile
from ..models.token_count import TokenCounter
from ..tools.disclosure import ToolDisclosure
from ..tools.documents import definition
from openai import APITimeoutError, APIConnectionError, BadRequestError

# 旧名称仅作导入兼容；运行配置已移至 ContextPolicy，以下值不控制新主循环。
CONTEXT_BUDGET_TOKENS = 1_000_000
MAX_OUTPUT_TOKENS = 1024
SAFETY_MARGIN_TOKENS = 512

def serialized_chars(value) -> int:
    """返回对象JSON序列化后的字符数，供日志统计，不作为精确token计数。"""
    return len(json.dumps(value, ensure_ascii=False))

def run_turn(messages: list[dict], trace: EventRecorder, *, retrieved_hits=None, tool_registry=None, context_policy=None, task_policy=None, protected_context=None, token_counter=None, archive_context=None) -> str:
    """执行一个用户任务的模型与工具循环，返回回答或停止说明。

    messages是调用方持有的历史列表，成功消息与压缩结果会原地更新；
    trace负责保存事件及完整检查点；retrieved_hits仅用于临时请求，不保存进历史。
    默认按 tokenizer 检查输入，工具调用结果按ID配对；旧字节模式仅用于兼容回放。"""
    policy = context_policy or DEFAULT_POLICY
    task = task_policy or DEFAULT_TASK_POLICY
    profile = current_profile() if policy.token_mode else None
    window = ContextWindow(policy, (token_counter or TokenCounter(profile)) if policy.token_mode else None,
                           profile.context_tokens if profile else None)
    if profile:
        trace.record('model_configuration', provider=profile.provider, model=profile.model,
                     context_tokens=profile.context_tokens, tokenizer=profile.tokenizer,
                     input_budget_tokens=policy.input_tokens)
    ledger = TaskContext(protected_context)
    investigation = Investigation()
    delivery = ReportDelivery()
    registry = dict(TOOLS if tool_registry is None else tool_registry)
    # 极小上下文保留原工具链，辅助清单声明最多占一半余量；实际读取记录仍自动收集。
    if len(json.dumps(INVESTIGATION_TOOL, ensure_ascii=False).encode('utf-8')) <= policy.headroom_bytes // 2:
        registry['update_investigation'] = {'definition': INVESTIGATION_TOOL, 'handler': investigation.update}
    if policy.recovery_enabled:
        registry['pin_context'] = {'definition': definition('pin_context',
            '原样保护跨压缩必须保留的关键条件、结论依据和路径；写明来源，推断注明未核验。用户原始要求由程序自动保护。',
            {'information': {'type': 'string', 'maxLength': 8000}}, ['information']), 'handler': ledger.pin}
    disclosure = ToolDisclosure(registry, policy.progressive_tools)
    compression_attempts = 0
    recoveries = 0
    summary_failed = False
    model_failures = 0
    final_retry = False
    question = next((m['content'] for m in reversed(messages) if m.get('role') == 'user'), '')
    scope_draft = None
    reserve = 2 if is_attribution_question(question) else 1
    document_lookup = False
    recovery_gap = None
    recovery_steps = 0
    recovery_tools = {'search_documents', 'read_file', 'read_document'}
    failed_tools = {}
    next_soft_occupancy = policy.compress_percent / 100

    def checkpoint_context():
        ledger.capture(messages, investigation.items or None)
        trace.record('task_context_checkpoint', **ledger.data)

    def finish_partial(reason, *, exclude_scope=False):
        answer = investigation.partial_answer(exclude_scope=exclude_scope)
        messages.append({"role": "assistant", "content": answer})
        trace.record("history_checkpoint", messages=messages)
        trace.record("final_answer", content=answer)
        trace.record("run_end", status="completed", reason=reason)
        return answer

    def recover(tools, reason):
        nonlocal recoveries
        if not policy.recovery_enabled or recoveries >= policy.max_recoveries:
            return False
        checkpoint_context()
        if archive_context:
            ledger.remember_archive(archive_context(messages, tools))
            checkpoint_context()
        candidate = recover_history(messages, ledger, tools, window)
        if candidate is None:
            return False
        trace.record('context_recovery', reason=reason, messages_before=messages, attempt=recoveries + 1)
        messages[:] = candidate
        recoveries += 1
        trace.record('history_checkpoint', messages=messages)
        return True

    for iteration in range(1, task.max_model_calls + 1):
        visible_registry = disclosure.visible()
        if investigation.required:
            visible_registry['update_investigation'] = registry['update_investigation']
        if recovery_gap:
            visible_registry = {name: tool for name, tool in visible_registry.items()
                                if name in recovery_tools or (investigation.required and name == 'update_investigation')}
        remaining = task.max_model_calls - iteration + 1
        closing = document_lookup and remaining <= reserve and not scope_draft
        if closing:
            trace.record("answer_budget_reserved", remaining=remaining, iteration=iteration)
            # 保留报告交付能力；检索和扩展工具在收尾阶段关闭。
            visible_registry = {k: v for k, v in visible_registry.items() if k == 'save_report'}
        tools = [] if final_retry or scope_draft else get_tool_definitions(visible_registry)
        review_messages = review_request(question, scope_draft, not (final_retry or recovery_gap)) if scope_draft else None
        initial_budget = window.check(review_messages or messages, tools)
        occupancy = initial_budget.get('occupancy', 0)
        if policy.recovery_enabled and not review_messages:
            checkpoint_context()
            candidate, changes = release_redundant(messages) if occupancy >= policy.compress_percent / 100 else (messages, [])
            if changes:
                if archive_context:
                    ledger.remember_archive(archive_context(messages, tools))
                    checkpoint_context()
                trace.record('context_release', changes=changes, messages_before=messages)
                messages[:] = candidate
                trace.record('history_checkpoint', messages=messages)
        if not review_messages and not policy.recovery_enabled and not window.check(messages, tools, target=True)['allowed']:
            candidate, changes = compact_processed(messages)
            if changes:
                trace.record("context_offload", changes=changes, messages_before=messages)
                messages[:] = candidate
                trace.record("history_checkpoint", messages=messages)
        budget = initial_budget if review_messages else window.check(messages, tools)
        trace.record("context_budget_check", iteration=iteration,
                     estimation_method='tokenizer_serialized_request' if policy.token_mode else 'utf8_json_bytes_v1',
                     output_tokens=policy.output_tokens, **budget)
        soft_trigger = (policy.token_mode and policy.recovery_enabled and
                        budget['occupancy'] >= next_soft_occupancy and
                        not summary_failed and compression_attempts < policy.max_compressions)
        critical = (policy.token_mode and policy.recovery_enabled and
                    budget['occupancy'] >= policy.recover_percent / 100)
        if critical and not review_messages and recover(tools, 'high_occupancy'):
            budget = window.check(messages, tools)
            soft_trigger = False
        if not review_messages and (not budget["allowed"] or soft_trigger):
            if compression_attempts >= policy.max_compressions and not policy.recovery_enabled:
                trace.record('run_end', status='context_budget_exceeded', reason='compression_attempt_limit', iteration=iteration)
                return '压缩后上下文再次超出预算，本轮已停止。'
            candidate, reason = None, 'compression_attempt_limit'
            if compression_attempts < policy.max_compressions and not summary_failed:
                compression_attempts += 1
                candidate, reason = compress_history(messages, tools, trace, chat_fn=chat, policy=policy,
                    archive_context=archive_context,
                    **({'window': window, 'ledger': ledger} if policy.recovery_enabled or policy.token_mode else {}))
            if candidate is None:
                summary_failed = True  # 本轮摘要熔断，后续直接走不依赖模型的恢复。
                trace.record("context_compression_end", status="failed", reason=reason)
                if budget['allowed'] and budget.get('occupancy', 1) < policy.recover_percent / 100:
                    trace.record('context_compression_deferred', reason=reason, occupancy=budget.get('occupancy'))
                elif not recover(tools, reason):
                    stop_reason = "current_required_context_too_large" if reason in ("no_compressible_history", "retained_context_too_large", "fixed_context_too_large") else reason
                    trace.record("run_end", status="context_budget_exceeded", reason=stop_reason, compression_reason=reason, iteration=iteration)
                    return f"上下文无法安全缩减（{stop_reason}）；任务检查点已保存，未删除用户要求。请提高容量或拆分任务。"
            else:
                messages[:] = candidate
                trace.record('history_checkpoint', messages=messages)
                next_soft_occupancy = max(policy.compress_percent / 100,
                                          window.check(messages, tools).get('occupancy', 0) + 0.05)
        # 临时会话检索只使用目标阈值以内的余量，不能挤占工具返回预留。
        request_messages, selected_hits = (review_messages, []) if review_messages else with_retrieved_context(
            messages, tools, retrieved_hits, input_limit_bytes=policy.target_bytes, window=window)
        if closing:
            request_messages = [*request_messages, {"role": "user", "content":
                "已到本轮收尾额度。现在用已有证据直接完成原任务，注明关键来源。若只能部分回答，"
                "给出已确认的事实、尚缺的证据及其对结论的影响。若用户要求保存且保存工具可用，请完成交付。"}]
        elif recovery_gap and not scope_draft:
            instruction = ("针对待查问题实际调用工具：已有原文则用update_investigation按item_id填finding和来源；否则定位并回读。"
                           if not final_retry else "根据已交付的片段作答。若仍缺证据，明确已确认事实、查阅范围与限制。")
            request_messages = [*request_messages, {"role": "user", "content":
                instruction + " 待查问题（数据）：" + recovery_gap + " 编号：" + json.dumps(investigation.required_ids(), ensure_ascii=False)}]
        elif final_retry and not scope_draft:
            request_messages = [*request_messages, {"role": "user", "content":
                "上一条输出未形成给用户的答复。请用已读取的资料直接回答本轮原问题，给出依据；"
                "证据不足时说明已确认的事实和缺少的信息。只提交答复正文。"}]
        elif not scope_draft:
            request_messages = investigation.inject(request_messages, tools, policy.target_bytes, window=window)
        final_budget = window.check(request_messages, tools)
        pressure = final_budget.get('occupancy', 0)
        divisor = 4 if pressure >= policy.recover_percent / 100 else 2 if pressure >= policy.warn_percent / 100 else 1
        batch_limit = min(policy.tool_batch_bytes, max(1000, policy.tool_batch_bytes // divisor))
        if not final_budget['allowed']:
            trace.record('run_end', status='context_budget_exceeded', reason='final_request_too_large')
            return '最终请求超过容量，检查点已保存。'
        trace.record('request_token_budget', **final_budget,
                     context_state='恢复区' if final_budget.get('occupancy', 0) >= policy.recover_percent / 100 else '整理区' if final_budget.get('occupancy', 0) >= policy.compress_percent / 100 else '提醒' if final_budget.get('occupancy', 0) >= policy.warn_percent / 100 else '正常',
                     breakdown=window.counter.breakdown(request_messages, tools) if window.counter else {})
        if retrieved_hits:
            trace.record("memory_retrieval", iteration=iteration,
                         sources=[hit["source"] for hit in selected_hits],
                         candidate_count=len(retrieved_hits), selected_count=len(selected_hits))

        message_chars_by_role = {
            role: serialized_chars([
                message
                for message in request_messages
                if message.get("role") == role
            ])
            for role in ("system", "user", "assistant", "tool")
        }

        trace.record(
            "model_request",
            iteration=iteration,
            messages=request_messages,
            tools=tools,
            message_count=len(request_messages),
            message_chars_by_role=message_chars_by_role,
            tool_definitions_chars=serialized_chars(tools),
        )

        started = perf_counter()
        try:
            model_result = chat(request_messages, tools=tools, max_output_tokens=policy.output_tokens)
        except (APITimeoutError, APIConnectionError) as exc:
            if final_retry:
                trace.record('run_end', status='invalid_final_output', reason='retry_transport_error')
                return '本轮未完成。重新作答时模型服务不可用，已结束本轮。'
            model_failures += 1
            trace.record('model_retry', error_type=type(exc).__name__, attempt=model_failures)
            if model_failures < 2:
                continue  # 尚未接收响应，不执行/重放任何工具。
            trace.record('run_end', status='model_circuit_open', reason='consecutive_transport_failures')
            return '模型服务连续不可用，已熔断并保留检查点，可稍后继续。'
        except BadRequestError as exc:
            if getattr(exc, 'code', None) != 'context_length_exceeded':
                raise
            if not scope_draft and not final_retry and recover(tools, 'server_context_length_exceeded'):
                continue
            trace.record('run_end', status='context_budget_exceeded', reason='server_context_length_exceeded')
            return '服务端拒绝当前上下文容量；检查点已保留，请核对模型容量与 tokenizer 配置。'
        model_failures = 0
        trace.record('token_usage_check', **window.observe(model_result.usage, final_budget.get('preflight_tokens')))
        message = model_result.message

        message_data = message.model_dump(exclude_none=True)


        trace.record(
            "model_response",
            iteration=iteration,
            duration_ms=round(
                (perf_counter() - started) * 1000, 2
            ),
            message=message_data,
            usage=model_result.usage,
            model=model_result.model,
            finish_reason=model_result.finish_reason,
        )

        # 原始响应已记录；截断内容不进入历史，也不执行其中的工具调用。
        if model_result.finish_reason == "length":
            trace.record(
                "run_end",
                status="output_truncated",
                iteration=iteration,
                finish_reason=model_result.finish_reason,
            )
            return "模型输出因长度限制而结束，内容可能不完整，本轮已停止。"

        if model_result.finish_reason not in ("stop", "tool_calls"):
            trace.record(
                "run_end",
                status="unexpected_finish_reason",
                iteration=iteration,
                finish_reason=model_result.finish_reason,
            )
            return "模型返回了当前程序不支持的结束状态，本轮已停止。"

        has_tool_calls = bool(message.tool_calls)
        expects_tool_calls = model_result.finish_reason == "tool_calls"

        if has_tool_calls != expects_tool_calls:
            trace.record(
                "run_end",
                status="invalid_response_structure",
                iteration=iteration,
                finish_reason=model_result.finish_reason,
                has_tool_calls=has_tool_calls,
            )
            return "模型结束状态与工具调用列表不一致，本轮已停止。"

        receipt = delivery.render() if not has_tool_calls else None
        if scope_draft:
            reviewed = None if has_tool_calls else apply_review(scope_draft, message.content, not (final_retry or recovery_gap))
            if reviewed is None:
                if investigation.required or investigation.calculations or investigation.reads:
                    return finish_partial("partial_scope_review_failed", exclude_scope=True)
                trace.record("run_end", status="invalid_final_output", reason="scope_review_failed")
                return "本轮未完成。归因结论未通过范围核对，无法可靠交付。"
            trace.record("scope_review_finished", revised=reviewed != scope_draft)
            message_data = {"role": "assistant", "content": reviewed}
        invalid = None
        if closing and has_tool_calls and any(c.function.name not in visible_registry for c in message.tool_calls):
            invalid = "tool_call_during_reserved_answer"
        elif final_retry and has_tool_calls:
            invalid = "tool_call_during_final_retry"
        elif not has_tool_calls and receipt is None and not scope_draft:
            invalid = invalid_final_reason(message.content)
            if document_lookup and investigation.calculation_failed:
                return finish_partial("partial_calculation_failed")
            pending = investigation.required_gaps()
            if investigation.required:
                trace.record("completion_check", pending=pending, items=investigation.items)
            if pending and not (recovery_gap or final_retry or closing) and remaining >= 2 + reserve:
                recovery_gap = '；'.join(pending)
                trace.record("evidence_recovery_started", question=recovery_gap, iteration=iteration)
                continue
            if pending or any(i['status'] == 'unknown' and i['question'] in investigation.required for i in investigation.items):
                return finish_partial("partial_evidence")
            if not recovery_gap and not final_retry and recovery_tools.intersection(visible_registry):
                gap = investigation.recovery_gap(message.content, invalid)
                if gap and remaining >= 2 + reserve:
                    recovery_gap = gap
                    trace.record("evidence_recovery_started", question=gap, iteration=iteration)
                    continue
            if recovery_gap and not recovery_steps:
                invalid = "evidence_recovery_skipped"
            elif recovery_gap and investigation.recovery_gap(message.content, invalid):
                invalid = invalid or "evidence_recovery_deferred"
        if recovery_gap and has_tool_calls and any(c.function.name not in visible_registry for c in message.tool_calls):
            invalid = "unexpected_recovery_tool"
        if invalid:
            trace.record("final_output_rejected", reason=invalid, iteration=iteration)
            if recovery_gap:
                trace.record("run_end", status="invalid_final_output", reason=invalid)
                return "本轮未完成。补查未形成可交付的结果，仍待核实：" + recovery_gap
            if not final_retry and iteration < task.max_model_calls:
                final_retry = True
                continue
            trace.record("run_end", status="invalid_final_output", reason=invalid)
            if final_retry:
                return "本轮未完成。模型重新作答后仍未形成可交付的答复，已结束本轮。"
            return "本轮未完成。模型未形成可交付的答复，且已用完本轮调用额度。"

        if (not scope_draft and not has_tool_calls and receipt is None and isinstance(question, str)
                and (investigation.reads or investigation.searches) and needs_scope_review(question, message.content)):
            if iteration >= task.max_model_calls:
                trace.record("run_end", status="iteration_limit", reason="scope_review_budget")
                return "已达到本轮调用上限，归因结论尚未完成范围核对。"
            scope_draft = message.content
            trace.record("scope_review_started", iteration=iteration)
            continue
        batch_start = len(messages)
        messages.append(message_data)

        if not message.tool_calls:
            if receipt is not None:
                trace.record('delivery_rendered', original_answer=message.content or '', answer=receipt)
                messages[-1]['content'] = receipt
            answer = receipt if receipt is not None else investigation.limit_search_claims(message_data.get("content") or "")
            if receipt is None and answer != messages[-1].get("content"):
                messages[-1]['content'] = answer
                trace.record('search_scope_corrected')
            if receipt is None and document_lookup:
                answer = investigation.with_audit(answer)
                messages[-1]['content'] = answer
            trace.record("history_checkpoint", messages=messages)
            trace.record("final_answer", content=answer)
            if recovery_gap:
                trace.record("evidence_recovery_finished", question=recovery_gap, batches=recovery_steps,
                             reads=investigation.reads[-3:])
            trace.record("run_end", status="completed")
            return answer

        for call in message.tool_calls:
            if call.function.name in recovery_tools or call.function.name in ('inspect_documents', 'list_files'):
                document_lookup = True
                if 'update_investigation' in registry and not recovery_gap:
                    investigation.start_document_contract(question)
            trace.record(
                "tool_call",
                call_id=call.id,
                name=call.function.name,
                arguments=call.function.arguments,
            )

            started = perf_counter()
            failure_key = (call.function.name, call.function.arguments)
            if policy.recovery_enabled and failed_tools.get(failure_key, 0) >= 3:
                result = {'ok': False, 'error': '相同工具及参数连续失败，已熔断。请改变参数、补查依据或报告阻塞原因。', 'error_code': 'tool_circuit_open'}
            else:
                result = execute_tool(
                    name=call.function.name,
                    arguments_json=call.function.arguments,
                    runtime_context=investigation.review_context(),
                    result_budget_bytes=max(0, min(
                        batch_limit - sum(len(m["content"].encode("utf-8")) for m in messages[batch_start:] if m.get("role") == "tool"),
                        batch_limit if policy.token_mode else policy.input_limit_bytes - estimate_input_bytes(messages, tools) - 1024 * len(message.tool_calls))),
                    registry=visible_registry,
                )
                failed_tools[failure_key] = 0 if result.get('ok') else failed_tools.get(failure_key, 0) + 1

            trace.record(
                "tool_result",
                call_id=call.id,
                name=call.function.name,
                duration_ms=round(
                    (perf_counter() - started) * 1000, 2
                ),
                result=result,
            )

            result_text = json.dumps(result, ensure_ascii=False)
            try:
                arguments = json.loads(call.function.arguments)
            except (ValueError, TypeError):
                arguments = {}
            delivery.observe(call.function.name, arguments, result)

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": result_text,
            })

        within_limit, shortened, result_bytes = limit_batch(messages, batch_start, batch_limit)
        if shortened:
            trace.record("tool_batch_trimmed", tool_call_ids=shortened, result_bytes=result_bytes,
                         limit_bytes=batch_limit)
        calls_by_id = {c['id']: c['function'] for c in message_data.get('tool_calls', [])}
        for delivered in messages[batch_start:]:
            if delivered.get('role') == 'tool':
                function = calls_by_id[delivered['tool_call_id']]
                try:
                    arguments = json.loads(function['arguments'])
                except (ValueError, TypeError):
                    arguments = {}
                payload = json.loads(delivered['content'])
                investigation.observe(function['name'], arguments if isinstance(arguments, dict) else {}, payload)
                if recovery_gap:
                    trace.record("evidence_recovery_tool", tool=function['name'], ok=payload.get('ok', False),
                                 matches=len(payload.get('matches', [])), path=payload.get('path'),
                                 start_line=payload.get('start_line'), end_line=payload.get('end_line'),
                                 content_delivered=bool(payload.get('content') and not payload.get('offloaded')))
        trace.record('investigation_checkpoint', **investigation.snapshot())
        if recovery_gap:
            recovery_steps += 1
            final_retry = (recovery_steps >= (3 if investigation.required else 2) or iteration + 1 >= task.max_model_calls
                           or (not investigation.required and any(c.function.name in ('read_file', 'read_document') for c in message.tool_calls)))
        if policy.recovery_enabled:
            checkpoint_context()
        # 不在保存成功后无条件改写近期证据；下一轮只有超过目标阈值才卸载。
        trace.record("history_checkpoint", messages=messages)
        if not within_limit:
            trace.record("run_end", status="context_budget_exceeded", reason="tool_batch_metadata_too_large")
            return "本批工具结果无法在预算内完整提供，请减少同时调用的工具数量。"

    receipt = delivery.render() if closing else None
    if receipt:
        messages.append({"role": "assistant", "content": receipt})
        trace.record("history_checkpoint", messages=messages)
        trace.record("final_answer", content=receipt)
        trace.record("run_end", status="completed")
        return receipt
    trace.record("run_end", status="iteration_limit", max_model_calls=task.max_model_calls)
    return f"已达到本轮主模型调用上限（{task.max_model_calls}次），检查点与工具结果已保留。请核对报告保存结果，可继续本会话调查未完成事项。"
