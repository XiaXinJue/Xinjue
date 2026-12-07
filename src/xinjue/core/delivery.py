"""用实际报告工具回执生成交付文字，不重新推理报告内容。"""


class ReportDelivery:
    def __init__(self):
        self.saved = []
        self.failed = {}

    def observe(self, name, arguments, result):
        if name != 'save_report' or not isinstance(result, dict):
            return
        filename = arguments.get('filename', '未命名报告') if isinstance(arguments, dict) else '未命名报告'
        if not isinstance(filename, str):
            filename = '未命名报告'
        if result.get('ok') and isinstance(result.get('path'), str):
            self.saved.append(dict(result, filename=filename))
            self.failed.pop(filename, None)
        else:
            self.failed[filename] = result

    def render(self):
        if not self.saved and not self.failed:
            return None
        parts = []
        for result in self.saved:
            parts.append('已保存报告：' + result['path'])
            if result.get('delivery_excerpt'):
                parts.append('报告原文摘录（完整结论、来源和限制请见报告）：\n' + result['delivery_excerpt'])
            if result.get('evidence_review') == 'model_review_passed':
                parts.append('来源版本与行号已校验，报告分段模型复核未发现阻断问题；不保证语义判断无误或资料查全。')
            else:
                parts.append('仅校验来源位置与版本，未进行语义复核。')
            if result.get('suggestion_count'):
                parts.append(f"另有{result['suggestion_count']}条非阻断建议保留于运行日志，未加入报告。")
        for filename, result in self.failed.items():
            reason = result.get('error') or '保存未成功'
            label = '后续保存尝试未成功（已有成功报告保留）' if any(s['filename'] == filename for s in self.saved) else '尚未保存'
            parts.append(f'{label}：{filename}；{reason}')
            parts.extend(str(i) for i in result.get('issues', [])[:4])
            if result.get('draft_path'):
                parts.append('已保留未通过正式交付的草稿：' + result['draft_path'] + '；状态：' + result.get('draft_status', 'review_incomplete'))
            if result.get('draft_error'):
                parts.append(result['draft_error'])
        return '\n\n'.join(parts)
