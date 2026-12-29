"""Immutable registry of the core system prompts (metadata only).

The registry never stores prompt text: each entry keeps the module constant that
owns it and a short fingerprint, so a trace can say *which* prompt produced a span
without copying the prompt into the trace. Sources are imported lazily to avoid an
import cycle (the agents import the observability module).
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

REGISTRY_VERSION = 1


@dataclass(frozen=True)
class PromptSpec:
    prompt_id: str
    version: int
    sha256: str
    description: str


def normalize(text) -> str:
    """Canonical form: LF line endings, no trailing spaces, no surrounding blank lines."""
    lines = [line.rstrip() for line in str(text or '').replace('\r\n', '\n').split('\n')]
    return '\n'.join(lines).strip()


def fingerprint(text) -> str:
    return sha256(normalize(text).encode('utf-8')).hexdigest()[:12]


def _interviewer():
    from interview_agent.interviews.agent import SYSTEM_PROMPT
    return SYSTEM_PROMPT


def _materials():
    from interview_agent.materials.agent import SYSTEM_PROMPT
    return SYSTEM_PROMPT


def _coordinator():
    from interview_agent.career.coordinator import SYSTEM_PROMPT
    return SYSTEM_PROMPT


def _research():
    from interview_agent.career.research_agent import SYSTEM_PROMPT
    return SYSTEM_PROMPT


def _planner():
    from interview_agent.interview_prep.planning import SYSTEM_PROMPT
    return SYSTEM_PROMPT


# prompt_id -> (version, description, owner of the text)
_SOURCES = {
    'interviewer.system': (1, '面试官：读冻结 scope、按需读题、提交一个决策。', _interviewer),
    'materials.rewrite': (1, '材料 Agent：在冻结范围内改写与对齐简历材料。', _materials),
    'career.coordinator': (1, '求职协调器：读取目标并选择一个下一动作。', _coordinator),
    'research.agent': (1, '岗位研究 Agent：在受控工具内读取与汇总岗位。', _research),
    'prep.planner': (1, '面试准备规划：用只读工具生成冻结计划。', _planner),
}
_cache: dict[str, PromptSpec] = {}


def _load(prompt_id: str) -> PromptSpec:
    if prompt_id not in _cache:
        version, description, source = _SOURCES[prompt_id]
        _cache[prompt_id] = PromptSpec(prompt_id=prompt_id, version=version,
                                      sha256=fingerprint(source()), description=description)
    return _cache[prompt_id]


def describe(prompt_id: str) -> PromptSpec | None:
    return _load(prompt_id) if prompt_id in _SOURCES else None


def list_prompts() -> tuple[PromptSpec, ...]:
    return tuple(_load(prompt_id) for prompt_id in _SOURCES)


def attributes(spec: PromptSpec | None) -> dict:
    if spec is None:
        return {}
    return {'prompt_id': spec.prompt_id, 'prompt_version': spec.version,
            'prompt_sha256': spec.sha256}


def identify(text) -> PromptSpec | None:
    """The registered prompt with exactly this text, or None for an unregistered one."""
    wanted = normalize(text)
    if not wanted:
        return None
    for spec in list_prompts():
        if normalize(_SOURCES[spec.prompt_id][2]()) == wanted:
            return spec
    return None
