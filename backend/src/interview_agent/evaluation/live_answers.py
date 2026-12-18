"""Template matching for one live answer - not a semantic judgement.

The controlled answer set (``fixtures/evaluation/controlled-answers.json``) is
shared by the browser walk and the evaluation export. It is keyed by the stage
topic and the question variant (main / follow-up / retest), so two different
questions of the same topic get different answers. A match only says the answer
equals the fixture text for that (topic, variant); it never says the answer
addressed the question. Unknown topics or variants are reported as missing, and
the caller keeps the original question.
"""
import json
from pathlib import Path


def load_answers(path):
    """The controlled answer map: topic -> variant -> text."""
    return json.loads(Path(path).read_text(encoding='utf-8'))['topics']


def question_role(kind):
    """Main question, follow-up, retest or the raw kind."""
    if kind in (None, 'base'):
        return 'main'
    if kind in ('probe', 'adaptive'):
        return 'followup'
    if kind == 'retest':
        return 'retest'
    return str(kind)


def template_for(topic, role, answers):
    entry = (answers or {}).get(str(topic or '')) or {}
    return entry.get(str(role or 'main'))


def match(topic, role, text, answers):
    """'matched', 'missing_template' (unknown topic/variant) or 'mismatch'."""
    expected = template_for(topic, role, answers)
    if not expected:
        return 'missing_template'
    return 'matched' if text == expected else 'mismatch'


def repeated_answers(rows):
    """Answer event ids whose text repeats an earlier answer verbatim, in order."""
    seen, repeats = {}, []
    for row in rows or ():
        text = row.get('answer_text') or ''
        if not text:
            continue
        if text in seen:
            repeats.append({'answer_event': row.get('answer_event'),
                            'same_as': seen[text], 'question_id': row.get('question_id')})
        else:
            seen[text] = row.get('answer_event')
    return repeats
