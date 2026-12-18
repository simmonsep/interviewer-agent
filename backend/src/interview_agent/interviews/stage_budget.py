"""Worst-case model HTTP need for a staged interview, from the limits actually loaded.

Preparation and interview have separate fuses:

- ``interview_prep.billing``: at most ``MAX_PREPARATION_REQUESTS`` model requests per
  preparation, at most ``MAX_PREPARATION_HTTP_ATTEMPTS`` on one authorization, and the
  goal's ``training_model_requests`` must stay below 48.
- ``interviews.billing``: one interview policy's ``max_http_attempts`` (72) on the
  authorization, the goal and the session each below 80 requests, and one decision at
  most ``max_operation_attempts`` (5).

Every decision is one opening turn or one turn after a submitted answer, so a stage
with ``answers`` answers costs ``1 + answers`` decisions. The stages share the goal's
counter, which is why the total - not one stage - is what must fit.
"""


def staged_need(stage_answers, *, prep_per_stage=3, http_per_decision=5):
    """Return the step-by-step worst case for ``stage_answers`` (answer counts per stage)."""
    stages = list(stage_answers)
    preparation = prep_per_stage * len(stages)
    decisions = sum(1 + answers for answers in stages)
    interview = decisions * http_per_decision
    return {'stages': stages, 'preparation_requests': preparation,
            'decisions': decisions, 'interview_requests': interview,
            'total': preparation + interview}


def fits(need, *, preparation_attempts, interview_attempts, goal_gate, session_gate):
    """Which hard fuses the plan stays under (the money gate is separate)."""
    return {
        'preparation_authorization': need['preparation_requests'] <= preparation_attempts,
        'interview_authorization': need['interview_requests'] <= interview_attempts,
        'goal_total': need['total'] <= goal_gate,
        'session_total': need['total'] <= session_gate,
    }


def cumulative(stage_answers, *, prep_per_stage=3, http_per_decision=5,
               preparation_gate=48):
    """Advance the shared counter stage by stage, as admission sees it.

    A total under the goal gate is not enough: the preparation admission reads the
    counter *before* the next preparation, so a later stage can be refused even when
    the whole plan would fit.
    """
    rows, used = [], 0
    for index, answers in enumerate(stage_answers, 1):
        before = used
        used += prep_per_stage + (1 + answers) * http_per_decision
        rows.append({'stage': index, 'before_preparation': before,
                     'preparation_admitted': before + prep_per_stage <= preparation_gate,
                     'cumulative_after': used})
    return rows
