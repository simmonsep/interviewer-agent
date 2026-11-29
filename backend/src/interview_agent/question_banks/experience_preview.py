"""Extract visible questions without changing the raw interview transcript."""
import re
from typing import Annotated, Literal

from pydantic import Field, field_validator

from interview_agent.contracts.common import Contract
from interview_agent.contracts.practice import UuidString


class ExperiencePreviewInput(Contract):
    source_text: Annotated[str, Field(min_length=1, max_length=20_000)]
    use_for_training: bool = False

    @field_validator('source_text')
    @classmethod
    def readable_source(cls, value):
        if not value.strip() or any(
            (ord(char) < 32 and char not in '\t\r\n') or 0xD800 <= ord(char) <= 0xDFFF
            for char in value
        ):
            raise ValueError('readable_experience_text_required')
        return value


class ExtractedQuestion(Contract):
    question: str
    quote: str
    start: int
    end: int
    kind: Literal['explicit', 'reported']


class ExperiencePreview(Contract):
    preview_id: UuidString
    source_sha256: str
    source_text: str
    parser: Literal['explicit-questions-v1']
    questions: list[ExtractedQuestion]
    overlong_questions: int
    import_id: UuidString | None = None
    use_for_training: bool = False


class SetExperienceTraining(Contract):
    enabled: bool


class SavedExperienceSummary(Contract):
    preview_id: UuidString
    label: str
    question_count: int
    use_for_training: bool


class SavedExperienceList(Contract):
    items: list[SavedExperienceSummary]


SENTENCE = re.compile(r'[^。！？?!；;]+[。！？?!；;]*')
LIST_MARKER = re.compile(r'^\s*(?:[-*•]\s+|\d{1,3}[.、)）]\s*)?')
ANSWER_PREFIX = re.compile(r'^(?:答|答案|回答|我的回答|A\d*)\s*[:：]', re.IGNORECASE)
QUESTION_PREFIX = re.compile(
    r'^(?:面试官(?:追)?问(?:了)?\s*[:：]?|问题\s*[:：]|问\s*[:：]|Q\d*\s*[:：])\s*',
    re.IGNORECASE,
)
QUESTION_START = re.compile(r'^(?:怎么|怎样|如何|为什么|为何|什么是|能否|是否|请介绍|请解释|请描述)')


def extract_questions(source_text):
    questions = []
    seen = set()
    overlong = 0
    offset = 0
    for line in source_text.splitlines(keepends=True):
        in_answer = False
        for sentence in SENTENCE.finditer(line):
            quote = sentence[0].strip()
            candidate = quote[LIST_MARKER.match(quote).end():]
            if ANSWER_PREFIX.match(candidate):
                in_answer = True
                continue
            prefix = QUESTION_PREFIX.match(candidate)
            if prefix:
                in_answer = False
            if in_answer or candidate.startswith(('http://', 'https://')):
                continue
            if not (prefix or QUESTION_START.match(candidate) or candidate.endswith(('？', '?'))):
                continue
            question = candidate[prefix.end():] if prefix else candidate
            question = question.strip().rstrip('。；;').rstrip()
            key = ' '.join(question.rstrip('？?').split())
            if not key or key in seen:
                continue
            seen.add(key)
            if len(question) > 1000:
                overlong += 1
                continue
            start = offset + sentence.start() + len(sentence[0]) - len(sentence[0].lstrip())
            questions.append(ExtractedQuestion(
                question=question, quote=quote, start=start, end=start + len(quote),
                kind='reported' if prefix and candidate.startswith('面试官') else 'explicit',
            ).model_dump())
        offset += len(line)
    return {'parser': 'explicit-questions-v1', 'questions': questions, 'overlong_questions': overlong}
