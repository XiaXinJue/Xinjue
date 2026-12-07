"""将固定断言标注映射到实际复核单元；信号不是经人工确认的语义准确率。"""
from ..application.review_protocol import report_segments, sentence_segments


def score_case(case, decision, granularity):
    report = case['input']['report']
    units = (sentence_segments if granularity == 'sentence' else report_segments)(report)
    by_id = {item['id']:item for item in decision.get('claims', [])}
    labels=[]
    for label in case['annotations']:
        assert report[label['start']:label['end']] == label['quote']
        relevant = [u for u in units if u['start'] < label['end'] and u['end'] > label['start']]
        findings = [by_id[u['id']] for u in relevant if u['id'] in by_id]
        labels.append({'id':label['id'], 'quote':label['quote'], 'expected':label['expected'],
                       'unit_ids':[u['id'] for u in relevant],
                       'all_units_reviewed':bool(relevant) and len(findings)==len(relevant),
                       'unsupported_signal':any(f['assessment']=='unsupported' for f in findings),
                       'assessments':[f['assessment'] for f in findings],
                       'reasons':[f['reason'] for f in findings],
                       'caveat':'段落可能因其他断言被退回；须阅读reason确认是否准确定位本标签。'})
    code=decision.get('error_code')
    return {'false_accept':not case['expected_approved'] and decision['approved'],
            'false_reject':case['expected_approved'] and code=='report_needs_revision',
            'incomplete':code not in (None,'report_needs_revision'),
            'expected_report_verdict_matched':code in (None,'report_needs_revision') and decision['approved']==case['expected_approved'],
            'annotations':labels}
