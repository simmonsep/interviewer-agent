"""Every refusal the model can see is classified: repairable with a hint, or terminal."""
import asyncio

from interview_agent.interviews.agent import (REPAIR_GUIDANCE, SAFE_ERROR_CODES,
                                              TERMINAL_ERROR_CODES)


def test_every_visible_refusal_has_a_hint_or_is_terminal():
    # A new refusal code cannot be added without deciding one of the two.
    assert set(REPAIR_GUIDANCE) | TERMINAL_ERROR_CODES == SAFE_ERROR_CODES
    assert not (set(REPAIR_GUIDANCE) & TERMINAL_ERROR_CODES)
    assert all(isinstance(hint, str) and hint.strip() for hint in REPAIR_GUIDANCE.values())


def test_a_frozen_bank_refusal_carries_the_repair_hint():
    from test_bank_decision_repair import BankRepair, bank_scope

    state, topic_id = bank_scope()
    model = BankRepair(state, topic_id, {'question_text': 'SYNTHETIC-PRIVATE-CONTENT'})
    asyncio.run(__import__('interview_agent.interviews.agent', fromlist=['interview']).interview(
        state, model, asyncio.Event()))
    assert 'repair_hint' in model.feedback
    assert '冻结' in model.feedback['repair_hint']
    assert 'SYNTHETIC-PRIVATE-CONTENT' not in str(model.feedback)
