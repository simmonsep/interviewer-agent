import asyncio
import json
import shutil

import pytest

from interview_agent.api.__main__ import selector_loop
from interview_agent.evaluation.followup_prompt import VERSIONS, evaluate, load, scope_for
from interview_agent.evaluation.suite import sha
from interview_agent.interviews.agent import system_prompt_for
from interview_agent.interviews.followup_prompts import INSTRUCTIONS


def suite(project_root):
    return project_root / 'benchmarks/followup-prompt-v0.1'


def test_registered_prompt_only_changes_the_decision_block(project_root):
    _, cases, _ = load(suite(project_root))
    scope = scope_for(cases[0])
    before = system_prompt_for(scope, prefill_scope=True)
    revised = system_prompt_for(scope, prefill_scope=True, answer_prompt_version=VERSIONS[1])
    assert revised == before.replace(INSTRUCTIONS[VERSIONS[0]], INSTRUCTIONS[VERSIONS[1]], 1)
    assert system_prompt_for(scope, prefill_scope=True, answer_prompt_version=VERSIONS[0]) == before
    with pytest.raises(KeyError):
        system_prompt_for(scope, prefill_scope=True, answer_prompt_version='unreviewed-version')


def test_suite_rejects_changed_fixture_and_leaking_topic_family(project_root, tmp_path):
    target = tmp_path / 'suite'
    shutil.copytree(suite(project_root), target)
    cases_file = target / 'cases.jsonl'
    cases = [json.loads(line) for line in cases_file.read_text(encoding='utf-8').splitlines()]
    cases[-1]['family'] = cases[0]['family']
    cases_file.write_text('\n'.join(json.dumps(case) for case in cases), encoding='utf-8')
    with pytest.raises(ValueError, match='followup_suite_checksum_mismatch'):
        load(target)
    manifest_file = target / 'manifest.json'
    manifest = json.loads(manifest_file.read_bytes())
    manifest['sha256']['cases.jsonl'] = sha(cases_file)
    manifest_file.write_text(json.dumps(manifest), encoding='utf-8')
    with pytest.raises(ValueError, match='followup_suite_split_leak'):
        load(target)


def test_sdk_pair_preserves_contract_and_keeps_holdout_out_of_default_run(project_root):
    _, cases, oracles = load(suite(project_root))
    rows, reviews, keys = asyncio.run(evaluate(cases, oracles, ('development',)), loop_factory=selector_loop)
    assert [row['case'] for row in rows] == ['D01', 'D02', 'D03']
    assert all(row['arms'][0]['unchanged_wire_sha256'] == row['arms'][1]['unchanged_wire_sha256'] for row in rows)
    assert all(row['decision'] == 'pending' and set(row) == {
        'id', 'jd', 'previous_question', 'answer', 'X', 'Y', 'decision'} for row in reviews)
    assert keys['Q01']['case_id'] == 'D01' and 'case_id' not in reviews[0]
