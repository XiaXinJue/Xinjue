"""确定性报告分段与复核响应校验；不把结构通过等同于语义正确。"""
import re
import json


def report_segments(content):
    """覆盖全部非空正文，保留原文偏移；长段分片时全文仍供复核参考。"""
    segments = []
    for match in re.finditer(r'\S.*?(?=\r?\n[ \t]*\r?\n|\Z)', content, re.S):
        start, end = match.span()
        while start < end:
            stop = min(start + 800, end)
            if stop < end:
                boundary = max(content.rfind('\n', start, stop), content.rfind('。', start, stop))
                if boundary > start:
                    stop = boundary + 1
            text = content[start:stop]
            if text.strip():
                segments.append({'id': f'S{len(segments)+1}', 'start': start, 'end': stop, 'text': text})
            start = stop
    return segments


def strings(values, maximum=8):
    return (isinstance(values, list) and len(values) <= maximum
            and all(isinstance(v, str) and v.strip() and len(v) <= 600 for v in values))


def sentence_segments(content):
    """实验：按句末/分号和列表项切分；保留精确偏移，全文仍提供上下文。"""
    segments = []
    for paragraph in report_segments(content):
        text = paragraph['text']
        # 引号和括号内的句号不切开，避免把引用与来源、条件拆散。
        stack, start = [], 0
        pairs = {'“':'”', '「':'」', '『':'』', '（':'）', '(' : ')'}
        for index, char in enumerate(text):
            if char in pairs:
                stack.append(pairs[char])
            elif stack and char == stack[-1]:
                stack.pop()
            following = text[index+1:]
            boundary = not stack and (char in '。！？；' or char == '\n' and re.match(r'\s*(?:[-*+] |\d+[.)] )', following))
            if boundary or index == len(text)-1:
                stop = index+1
                if text[start:stop].strip():
                    absolute = paragraph['start']+start
                    segments.append({'id':f'S{len(segments)+1}', 'start':absolute,
                                     'end':paragraph['start']+stop, 'text':text[start:stop]})
                start = stop
    return segments


def validate_decision(value, segments, evidence):
    if not isinstance(value, dict) or 'claims' not in value or set(value) - {'claims', 'issues', 'suggestions'}:
        raise ValueError('claims required; only claims/issues/suggestions allowed')
    value.setdefault('issues', [])
    value.setdefault('suggestions', [])
    if not strings(value['issues']) or not strings(value['suggestions']):
        raise ValueError('invalid issues/suggestions')
    claims = value['claims']
    expected = {s['id']: s for s in segments}
    if not isinstance(claims, list) or len(claims) != len(expected):
        raise ValueError('missing segment decisions')
    seen = set()
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != {'id', 'kind', 'assessment', 'reason', 'evidence', 'counterexample'}:
            raise ValueError('invalid claim schema')
        sid = claim['id']
        if not isinstance(sid, str) or sid not in expected or sid in seen:
            raise ValueError('duplicate or unknown segment id')
        seen.add(sid)
        if claim['kind'] not in ('direct', 'inference', 'unknown', 'conflict', 'non_claim'):
            raise ValueError('invalid kind')
        if claim['assessment'] not in ('supported', 'unsupported', 'insufficient_evidence', 'not_applicable'):
            raise ValueError('invalid assessment')
        if not isinstance(claim['reason'], str) or not claim['reason'].strip() or len(claim['reason']) > 600:
            raise ValueError('invalid reason')
        if not isinstance(claim['counterexample'], str) or len(claim['counterexample']) > 600:
            raise ValueError('invalid counterexample')
        if claim['kind'] in ('inference', 'conflict') and not claim['counterexample'].strip():
            raise ValueError('inference/conflict requires counterexample analysis')
        if (claim['kind'] == 'non_claim') != (claim['assessment'] == 'not_applicable'):
            raise ValueError('non_claim must use not_applicable')
        if claim['kind'] == 'non_claim':
            lines = [line.strip() for line in expected[sid]['text'].splitlines() if line.strip()]
            if not all(re.fullmatch(r'#{1,6}\s+.+|\*\*[^*\n]{1,40}\*\*|[-*_=|: ]+|`{3,}[^`]*', line) for line in lines):
                raise ValueError('prose cannot be skipped as non_claim')
        refs = claim['evidence']
        if not isinstance(refs, list) or len(refs) > 6:
            raise ValueError('invalid evidence references')
        for ref in refs:
            if (not isinstance(ref, dict) or set(ref) != {'path', 'quote'}
                or not isinstance(ref['path'], str) or not isinstance(ref['quote'], str)
                or not ref['quote'].strip() or len(ref['quote']) > 800
                or quote_match(ref, evidence) is None):
                raise ValueError('evidence quote not present in supplied source')
        if claim['assessment'] == 'supported' and not refs:
            raise ValueError('supported statement requires source quote')
    return [dict(c, claim=expected[c['id']]['text'],
                 quote_matches=[quote_match(ref,evidence) for ref in c['evidence']]) for c in claims]


def quote_match(ref, evidence):
    """精确字符串、明确行号的离散原文行、执行记录完整字段投影；不做语义模糊匹配。"""
    for item in evidence:
        if item['path'] != ref['path']:
            continue
        quote, excerpt = ref['quote'], item['excerpt']
        if quote in excerpt:
            return 'exact'
        if item.get('coverage') == 'execution_records':
            try:
                projection, original = json.loads(quote), json.loads(excerpt)
                if isinstance(projection,dict) and projection and isinstance(original,dict):
                    # 数组必须完整相等，不能把部分目录条目冒充完整目录；序列化区分true与1。
                    if all(k in original and json.dumps(v,sort_keys=True,ensure_ascii=False)==json.dumps(original[k],sort_keys=True,ensure_ascii=False)
                           for k,v in projection.items()):
                        return 'runtime_projection'
            except (ValueError,TypeError):
                pass
        else:
            lines=quote.splitlines()
            if len(lines)>1 and all(re.fullmatch(r'[1-9]\d*: .*', line) for line in lines):
                numbers=[int(line.split(':',1)[0]) for line in lines]
                if numbers==sorted(set(numbers)) and all(line in excerpt.splitlines() for line in lines):
                    return 'numbered_lines'
    return None
