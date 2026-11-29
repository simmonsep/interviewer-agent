"""A brief, unscored entry question for JD bonus topics."""
import re

from .simulation import is_closing

VERSION = 'jd-familiarity-v1'
KIND = 'familiarity'

_DENIAL = re.compile(r'不(?:太|怎么|是很|很|够)?(?:了解|熟悉|掌握|懂|清楚)|不知道|只(?:是)?(?:听说过?|知道名字|听过名字)|'
                     r'\b(?:not (?:really )?familiar|unfamiliar|no idea)\b', re.I)
_NO_PRACTICE = re.compile(r'(?:没(?:有)?|未(?:曾)?|从未|不曾|并未)(?:实际|亲自|真正|系统地|怎么)?'
                          r'(?:使用|用|做|学|部署|搭建|接触|研究|了解)过?', re.I)
_INTENTION = re.compile(r'(?:想|希望|考虑|计划|打算|需要)(?:进一步|再|先)?(?:了解|熟悉|掌握|研究)')
_EXPOSURE = r'(?:有(?:些|一点|所)?了解|略有了解|了解|熟悉|掌握|用过|做过|学过|接触过|部署过|搭建过|研究过)'
_SELF = r'我(?:也|以前|之前|曾经|实际|亲自){0,3}(?:在[^，,。；;!?！？]{1,16}?)?'
_AFFIRMATION = re.compile(r'(?:^(?:(?:但(?:是)?|嗯)[，,\s]*)?|' + _SELF + ')' + _EXPOSURE +
                          r'|^(?:是的|yes)(?:[，,。.!！\s]|$)|' r"\b(?:i(?: am|'m) familiar|i(?: have|'ve) used|i know)\b", re.I)


def is_familiarity(question):
    return bool(question and question.get('kind') == KIND)


def confirmed(text):
    """Recognise clear self-reports and leave unclear answers unconfirmed."""
    text = text.strip()
    if _DENIAL.search(text) or text.endswith(('?', '？')):
        return False
    text = _INTENTION.sub('', _NO_PRACTICE.sub('', text)).lstrip('，,；;。 ')
    if re.search(r"\b(?:never used|haven't used|have not used|don't know|do not know)\b", text, re.I):
        return False
    return bool(_AFFIRMATION.search(text) or text.casefold().rstrip('。.!！') in ('是', '会', '有', '有的', 'yes'))


def optional_topics(rows):
    required = {identity for row in rows if row.get('importance') != 'optional' for identity in row['candidates']}
    return {identity: row['id'] for row in reversed(rows) if row.get('importance') == 'optional'
            for identity in row['candidates'] if identity not in required}


def available_questions(scope, identity, title, questions):
    policy = scope.get('policy', {})
    if policy.get('bonus_familiarity') != VERSION:
        return questions
    rows = scope.get('jd_coverage') or []
    requirement = optional_topics(rows).get(identity)
    if not requirement:
        return questions
    past = scope.get('question_history') or []
    current = scope.get('current_question') or {}
    answer = scope.get('answer') or {}
    if any(q['topic_id'] == identity and not is_familiarity(q) for q in past):
        return questions
    if (is_familiarity(current) and current['topic_id'] == identity and answer.get('question_id') == current['id']
            and not is_closing(policy, scope.get('remaining_seconds')) and confirmed(answer.get('text', ''))):
        return [q for q in questions if q['kind'] == 'base']
    if any(is_familiarity(q) and q.get('requirement_id') == requirement for q in past):
        return []
    asked = {q['topic_id'] for q in past}
    core_left = sum(row.get('importance') == 'core' and bool(row['candidates'])
                    and asked.isdisjoint(row['candidates']) for row in rows)
    reserve_project = policy.get('coverage', {}).get('version') == 'project-technical-v1' and 'project' not in asked
    if (is_closing(policy, scope.get('remaining_seconds'))
            or policy['max_questions'] - len(past) < core_left + 2 + reserve_project):
        return []
    question_id = identity + '-familiarity'
    name = title.rstrip('？?。 ')
    text = f'关于「{name}」，你有了解或实践经验吗？'
    return [{'id': question_id, 'kind': KIND, 'text': text, 'requirement_id': requirement,
             'submission': {'action': 'ask_question', 'topic_id': identity, 'question_id': question_id}}]
