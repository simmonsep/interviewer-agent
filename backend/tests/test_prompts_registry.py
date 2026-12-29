"""The prompt registry pins five core prompts by name and a stable short fingerprint."""
from interview_agent.prompts.registry import (PromptSpec, attributes, describe, fingerprint,
                                              identify, list_prompts, normalize)

CORE = {'interviewer.system', 'materials.rewrite', 'career.coordinator',
        'research.agent', 'prep.planner'}


def test_the_five_core_prompts_are_registered_with_stable_hashes():
    specs = list_prompts()
    assert {spec.prompt_id for spec in specs} == CORE
    assert all(isinstance(spec, PromptSpec) and len(spec.sha256) == 12 for spec in specs)
    # Immutable and deterministic: a second read returns the same fingerprints.
    assert {spec.prompt_id: spec.sha256 for spec in specs} == {
        spec.prompt_id: spec.sha256 for spec in list_prompts()}


def test_describe_and_attributes():
    spec = describe('interviewer.system')
    assert spec and spec.version == 1 and spec.sha256 == fingerprint(
        __import__('interview_agent.interviews.agent', fromlist=['SYSTEM_PROMPT']).SYSTEM_PROMPT)
    assert attributes(spec) == {'prompt_id': 'interviewer.system', 'prompt_version': 1,
                               'prompt_sha256': spec.sha256}
    assert describe('missing.prompt') is None and attributes(None) == {}


def test_normalisation_ignores_line_endings_and_trailing_space():
    assert normalize('a\r\nb  \n\n') == 'a\nb'
    assert fingerprint('a\r\nb') == fingerprint('a\nb')


def test_identify_matches_the_registered_text_only():
    from interview_agent.career.coordinator import SYSTEM_PROMPT
    assert identify(SYSTEM_PROMPT).prompt_id == 'career.coordinator'
    assert identify('一个未登记的提示词') is None and identify('') is None
