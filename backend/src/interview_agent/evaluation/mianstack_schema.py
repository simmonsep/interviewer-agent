"""Annotation schema for 面栈 interview-question style records (node 1).

One record per interview session, one turn per question a candidate could answer
independently (plan §2.2). The validator is deliberately strict about what a
record *claims*: a partial post may not claim a complete question order, a
follow-up must name the turn it follows and how that is known, and author
questions are kept apart from the site's suggested or supplementary ones.

No source text, resume, answer or login state is part of a record.
"""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from interview_agent.contracts.common import Contract

SCHEMA_VERSION = 'mianstack-annotation-v1'

ContentCategory = Literal['project_experience', 'technical_knowledge',
                          'technical_scenario_design', 'coding_handwritten',
                          'general_communication', 'bonus_familiarity']
QuestionStyle = Literal['basics', 'implementation', 'solution_compare', 'failure_boundary',
                        'troubleshooting', 'verification', 'extension_performance']
TurnRelation = Literal['main', 'followup', 'topic_switch', 'unknown']
TriggerClue = Literal['answer_evidence', 'interviewer_condition', 'not_stated']
Completeness = Literal['full', 'partial', 'unknown']
SourceKind = Literal['original', 'inferred', 'unknown']


class Source(Contract):
    entry_id: Annotated[str, Field(min_length=1, max_length=80)]
    read_url: Annotated[str, Field(min_length=1, max_length=2048)]
    original_url: Annotated[str, Field(min_length=1, max_length=2048)]
    collected_at: Annotated[str, Field(pattern=r'^\d{4}-\d{2}-\d{2}$')]
    original_viewable: Literal['yes', 'no', 'unknown'] = 'unknown'
    dedup_id: Annotated[str, Field(min_length=1, max_length=120)]
    job_source: SourceKind = 'unknown'
    round_source: SourceKind = 'unknown'


class Session(Contract):
    job: Annotated[str, Field(min_length=1, max_length=60)]
    round: Annotated[str, Field(max_length=40)] = ''
    recruitment_type: Annotated[str, Field(max_length=40)] = ''
    language: Literal['zh', 'en', 'mixed'] = 'zh'
    completeness: Completeness
    # A partial preview may not claim an order it did not see.
    question_order: Literal['confirmed', 'partial', 'unknown'] = 'unknown'
    end_state: Annotated[str, Field(max_length=80)] = ''


class QuestionStyleField(Contract):
    primary: QuestionStyle
    secondary: Annotated[list[QuestionStyle], Field(max_length=3)] = []

    @model_validator(mode='after')
    def distinct(self):
        if self.primary in self.secondary or len(set(self.secondary)) != len(self.secondary):
            raise ValueError('style_tags_must_be_distinct')
        return self


class TurnRelationField(Contract):
    relation: TurnRelation
    # The turn this follows, when the relation is a follow-up.
    after_turn: Annotated[int, Field(ge=0)] | None = None
    trigger: TriggerClue = 'not_stated'

    @model_validator(mode='after')
    def followup_names_its_parent(self):
        if self.relation == 'followup' and self.after_turn is None:
            raise ValueError('followup_requires_after_turn')
        if self.relation != 'followup' and self.after_turn is not None:
            raise ValueError('after_turn_only_for_followup')
        return self


class Evidence(Contract):
    locator: Annotated[str, Field(min_length=1, max_length=300)]
    annotation_version: Annotated[str, Field(min_length=1, max_length=40)] = SCHEMA_VERSION
    review_status: Literal['single', 'double', 'adjudicated'] = 'single'
    # The author's own question and the site's suggestion are never merged.
    author_question: Annotated[str, Field(min_length=1, max_length=400)]
    site_suggestion: Annotated[str, Field(max_length=400)] = ''


class Turn(Contract):
    turn: Annotated[int, Field(ge=0)]
    content_category: Annotated[list[ContentCategory], Field(min_length=1, max_length=3)]
    question_style: QuestionStyleField
    turn_relation: TurnRelationField
    annotation_evidence: Evidence


class SessionRecord(Contract):
    schema_version: Literal[SCHEMA_VERSION] = SCHEMA_VERSION
    session_id: Annotated[str, Field(min_length=1, max_length=120)]
    source: Source
    session: Session
    turns: Annotated[list[Turn], Field(min_length=1, max_length=80)]

    @model_validator(mode='after')
    def consistent(self):
        numbers = [turn.turn for turn in self.turns]
        if len(set(numbers)) != len(numbers):
            raise ValueError('duplicate_turn_number')
        if self.session.completeness == 'partial' and self.session.question_order == 'confirmed':
            raise ValueError('partial_session_cannot_claim_confirmed_order')
        known = set(numbers)
        for turn in self.turns:
            after = turn.turn_relation.after_turn
            if after is not None and after not in known:
                raise ValueError('followup_after_unknown_turn')
            if after is not None and after >= turn.turn:
                raise ValueError('followup_must_follow_an_earlier_turn')
        return self


def validate(record):
    """Validate one record (a dict or a JSON string) and return the typed model."""
    if isinstance(record, (str, bytes)):
        return SessionRecord.model_validate_json(record)
    return SessionRecord.model_validate(record)
