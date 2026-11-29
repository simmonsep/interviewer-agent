"""Confirmation and source mappings for raw interview experience previews."""
from typing import Annotated

from pydantic import Field, ValidationError, model_validator

from interview_agent.contracts.common import Contract
from interview_agent.contracts.practice import UuidString
from interview_agent.storage.errors import ApiError
from .contracts import BankItem, BankRef, PRIVATE_BANK_LIMIT, QUESTIONS_PER_BANK, Role, Slug
from .experience_preview import ExtractedQuestion


class ExperienceSelection(Contract):
    start: Annotated[int, Field(ge=0)]
    question: Annotated[str, Field(min_length=1, max_length=1000)] | None = None


class ExperienceConfirmation(Contract):
    source_sha256: Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
    role: Role
    questions: Annotated[list[ExperienceSelection], Field(min_length=1, max_length=QUESTIONS_PER_BANK * PRIVATE_BANK_LIMIT)]

    @model_validator(mode='after')
    def unique_source_positions(self):
        if len({item.start for item in self.questions}) != len(self.questions):
            raise ValueError('duplicate_experience_question')
        return self


class ExperienceBank(BankRef):
    name: str
    item_count: int


class ExperienceImportedQuestion(ExtractedQuestion):
    original_question: str
    bank: BankRef
    item_id: Slug


class ExperienceImport(Contract):
    import_id: UuidString
    preview_id: UuidString
    source_sha256: str
    source_text: str
    role: Role
    banks: list[ExperienceBank]
    questions: list[ExperienceImportedQuestion]

    def source_label(self):
        return self.banks[0].name.split(' (', 1)[0]


class ExperienceImportSummary(Contract):
    import_id: UuidString
    label: str
    role: Role
    question_count: int


class ExperienceImportList(Contract):
    imports: list[ExperienceImportSummary]


def reviewed_questions(preview, confirmation):
    candidates = {item['start']: item for item in preview['result']['questions']}
    result = []
    for selected in sorted(confirmation.questions, key=lambda item: item.start):
        original = candidates.get(selected.start)
        if original is None:
            raise ApiError('experience_question_unavailable', 400)
        question = original['question'] if selected.question is None else selected.question
        title = ' '.join(question.split())[:80]
        try:
            item = BankItem(
                item_id=f"q-{selected.start}", roles=[confirmation.role], kind='short_answer',
                title=title, question=question, source_note='用户确认的面经条目',
            )
        except ValidationError:
            raise ApiError('experience_question_invalid', 400) from None
        result.append((original, item))
    return result
