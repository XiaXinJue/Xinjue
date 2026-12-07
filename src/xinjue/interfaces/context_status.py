"""终端单行上下文状态；重定向输出采用普通文本，不写ANSI控制码。"""
import sys
import shutil
import unicodedata


class ContextStatus:
    def __init__(self, details, stream=None):
        self.details = details
        self.stream = stream or sys.stdout
        self.budget = None
        self.cache = None
        self.actual = None
        self.visible = False

    def line(self):
        if not self.budget:
            return ''
        b = self.budget
        def short(value):
            return f'{value / 1_000_000:.1f}M' if value >= 1_000_000 else f'{value / 1000:.1f}k' if value >= 1000 else str(value)
        cache = '未知' if self.cache is None else f'{self.cache:.0%}'
        actual = '未知' if self.actual is None else short(self.actual)
        return (f"上下文 ≈{short(b['budgeted_input_tokens'])}/{short(b['input_limit_tokens'])} {b['occupancy']:.1%}"
                f" | {b.get('context_state', '正常')} | 窗口{short(b['context_capacity_tokens'])} | 上次实际{actual} | 缓存{cache}")

    def __call__(self, entry):
        event, data = entry['event'], entry['data']
        if event not in ('run_start', 'run_end', 'request_token_budget', 'token_usage_check',
                         'tool_call', 'tool_result', 'context_compression_end', 'memory_retrieval', 'document_usage'):
            return
        tty = self.stream.isatty()
        if self.visible and tty:
            self.stream.write('\r\033[2K')
        if event == 'run_start':
            self.budget, self.cache, self.actual = None, None, None
        if event == 'request_token_budget' and 'occupancy' in data:
            self.budget = data
        elif event == 'token_usage_check':
            self.cache = data.get('cache_hit_ratio')
            self.actual = data.get('actual_input_tokens')
        self.details(entry)
        line = self.line()
        if tty and line:
            width, used, clipped = shutil.get_terminal_size().columns - 1, 0, ''
            for char in line:
                used += 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1
                if used > width:
                    break
                clipped += char
            self.stream.write(clipped + ('\n' if event == 'run_end' else ''))
            self.stream.flush()
        elif not tty and line and event in ('request_token_budget', 'run_end'):
            self.stream.write('[上下文] ' + line + '\n')
        self.visible = bool(tty and line and event != 'run_end')
