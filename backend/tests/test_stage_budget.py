"""Section 2: the staged budget formula against the limits the code actually loads."""
from interview_agent.interviews.stage_budget import fits, staged_need


def test_a_short_live_sample_fits_every_fuse():
    from interview_agent.interview_prep.billing import (
        MAX_PREPARATION_HTTP_ATTEMPTS, MAX_PREPARATION_REQUESTS,
    )
    from interview_agent.interviews.billing import InterviewPolicy

    policy = InterviewPolicy.load('configs/ja05-deepseek-flash.json')
    assert MAX_PREPARATION_REQUESTS == 3
    assert MAX_PREPARATION_HTTP_ATTEMPTS == 48
    assert policy.max_http_attempts == 72 and policy.max_operation_attempts == 5

    # 一面 1 答, 二面 2 答 (one extra follow-up), 三面 1 答, HR 1 答.
    need = staged_need([1, 2, 1, 1])
    assert need == {'stages': [1, 2, 1, 1], 'preparation_requests': 12,
                    'decisions': 9, 'interview_requests': 45, 'total': 57}
    checked = fits(need, preparation_attempts=MAX_PREPARATION_HTTP_ATTEMPTS,
                   interview_attempts=policy.max_http_attempts,
                   goal_gate=80, session_gate=80)
    assert all(checked.values()), checked


def test_before_hr_preparation_the_first_three_stages_need_at_most_44():
    assertion = staged_need([1, 2, 1])
    assert assertion['preparation_requests'] == 9
    assert assertion['decisions'] == 7
    assert assertion['total'] == 44


def test_a_four_answer_stage_exceeds_the_goal_gate_only_at_the_total():
    # 14 answers (4/4/3/3) is the earlier full-length sample: 4 preps + 18 decisions.
    need = staged_need([4, 4, 3, 3])
    assert need['decisions'] == 18
    assert need['total'] == 102
    checked = fits(need, preparation_attempts=48, interview_attempts=72,
                   goal_gate=80, session_gate=80)
    assert checked['preparation_authorization'] is True
    assert checked['interview_authorization'] is False
    assert checked['goal_total'] is False


def test_each_stage_alone_fits_but_the_shared_counter_is_what_counts():
    # Three stages at five answers each: each is small, the sum is not.
    one = staged_need([5])
    assert fits(one, preparation_attempts=48, interview_attempts=72,
                goal_gate=80, session_gate=80)['goal_total'] is True
    three = staged_need([5, 5, 5])
    assert three['decisions'] == 18 and three['total'] == 9 + 18 * 5
    assert fits(three, preparation_attempts=48, interview_attempts=72,
                goal_gate=80, session_gate=80)['goal_total'] is False

def test_the_counterexample_2_2_1_1_is_refused_before_hr_even_though_the_total_fits():
    from interview_agent.interviews.stage_budget import cumulative

    # Total is 62 (under the 80 goal gate) but the shared counter reaches 49 before HR.
    rows = cumulative([2, 2, 1, 1])
    assert [row['before_preparation'] for row in rows] == [0, 18, 36, 49]
    assert [row['preparation_admitted'] for row in rows] == [True, True, True, False]
    assert rows[-1]['cumulative_after'] == 62

    # The requested sample stays admissible everywhere.
    sample = cumulative([1, 2, 1, 1])
    assert [row['before_preparation'] for row in sample] == [0, 13, 31, 44]
    assert all(row['preparation_admitted'] for row in sample)
    assert sample[-1]['cumulative_after'] == 57
def test_the_three_stage_holdout_sample_fits_at_44():
    from interview_agent.interviews.stage_budget import cumulative
    rows = cumulative([1, 2, 1])
    assert [row['cumulative_after'] for row in rows] == [13, 31, 44]
    assert all(row['preparation_admitted'] for row in rows)
def test_the_goal_request_limit_defaults_to_80_and_can_be_raised_explicitly(monkeypatch):
    from interview_agent.interviews.billing import goal_request_limit
    monkeypatch.delenv('INTERVIEW_GOAL_REQUEST_LIMIT', raising=False)
    assert goal_request_limit() == 80
    monkeypatch.setenv('INTERVIEW_GOAL_REQUEST_LIMIT', '160')
    assert goal_request_limit() == 160