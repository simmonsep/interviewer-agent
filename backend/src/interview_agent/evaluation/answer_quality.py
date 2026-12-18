"""Deterministic answer-quality findings for the reflection scorer.

Not a semantic judge: it names structural defects a reviewer can re-check -
verbatim restatement of the reference, missing verification or trade-off, a
generic (non-scenario) topic, and a main question repeated from an earlier stage.
The score is a weighted sum of those findings, calibrated against the r3 human
double review (see ``calibrate``).
"""
from dataclasses import dataclass, field

VERIFICATION = ('验证', '测试', '监控', '指标', '日志', '对账', '回滚', '灰度', '压测')
TRADEOFF = ('取舍', '权衡', '代价', '优先', '成本', '折中', '上限', '边界')
SCENARIO_PREFIXES = ('depth-', 'biz-', 'hr-')
WEIGHTS = {'verification': 0.10, 'tradeoff': 0.10, 'scenario': 0.30,
           'restates': -0.35, 'repeat': -0.20}
BASE = 0.5


@dataclass
class Finding:
    answer: str
    score: float
    flags: dict = field(default_factory=dict)

    @property
    def defects(self):
        return [name for name, value in self.flags.items() if value and name in ('restates', 'repeat')]

    @property
    def strengths(self):
        return [name for name, value in self.flags.items() if value and name not in ('restates', 'repeat')]


def _bigrams(text):
    text = ''.join(text.split())
    return {text[index:index + 2] for index in range(len(text) - 1)}


def restates_reference(answer, reference):
    """Share of the answer's bigrams that also occur in the cited reference text."""
    if not answer or not reference:
        return False
    answer_pairs, reference_pairs = _bigrams(answer), _bigrams(reference)
    if not answer_pairs:
        return False
    return len(answer_pairs & reference_pairs) / len(answer_pairs) >= 0.6


def score_answer(answer_text, evidence_quote, topic_id, question_id, seen_ids=(), label=None):
    flags = {
        'supported': label == 'supported_in_this_answer',
        'unresolved': label in ('needs_probe', 'inconclusive'),
        'verification': any(word in (answer_text or '') for word in VERIFICATION),
        'tradeoff': any(word in (answer_text or '') for word in TRADEOFF),
        'scenario': str(topic_id or '').startswith(SCENARIO_PREFIXES),
        'restates': restates_reference(answer_text, evidence_quote),
        'repeat': bool(question_id) and question_id in set(seen_ids or ()),
    }
    total = BASE + sum(WEIGHTS.get(name, 0.0) for name, value in flags.items() if value)
    return Finding(answer=question_id or '', score=max(0.0, min(1.0, round(total, 3))), flags=flags)


def stage_means(record):
    """Mean score per stage for one exported live run."""
    by_stage, seen = {}, set()
    for item in record.get('answers') or ():
        observation = (item.get('observations') or [{}])[0]
        finding = score_answer(item.get('answer_text'),
                               observation.get('evidence_quote'),
                               (item.get('question') or {}).get('topic'),
                               (item.get('question') or {}).get('id'), seen,
                               observation.get('label'))
        if finding.flags.get('repeat') is False and (item.get('question') or {}).get('id'):
            seen.add(item['question']['id'])
        by_stage.setdefault(item.get('stage'), []).append(finding.score)
    return {stage: round(sum(values) / len(values), 3) for stage, values in by_stage.items()}
