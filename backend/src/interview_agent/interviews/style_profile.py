"""Mianstack style profile: selection, compact hints and shadow suggestions (node 3).

Shadow mode never changes what is asked. It computes what the profile *would*
suggest and records it with the reason it did or did not apply:

- ``core_gap_priority``: a JD core gap already outranks the suggestion;
- ``no_resume_fallback``: no resume material, so the question is carried by the JD;
- ``strict_scope``: the user restricted the bank/material scope;
- ``profile_missing``: no enabled group for this role/round/type;
- ``budget_tight``: the remaining questions or time are too short;
- ``disabled``: the mode is off.

The profile carries no source text, resume, answer or login state; the loader
rejects content that looks like any of them.
"""
import json
from pathlib import Path

MODES = ('off', 'shadow')
FALLBACKS = ('core_gap_priority', 'no_resume_fallback', 'strict_scope',
             'profile_missing', 'budget_tight', 'disabled')
DEFAULT_PROFILE = Path(__file__).resolve().parents[1] / 'data' / 'style-profile' / 'v1.json'
FORBIDDEN_MARKERS = ('source_text', 'original_text', 'answer_text', 'resume_text',
                     'login', 'cookie', 'api_key')
MAX_HINTS = 3


def load_profile(path=None):
    """The versioned profile JSON, or None when the file is absent."""
    path = Path(path or DEFAULT_PROFILE)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    blob = json.dumps(data, ensure_ascii=False).lower()
    if any(marker in blob for marker in FORBIDDEN_MARKERS):
        raise ValueError('profile_content_rejected')
    for group in (data.get('groups') or {}).values():
        for hint in group.get('hints') or ():
            if set(hint) - {'style', 'applies_when', 'version'}:
                raise ValueError('profile_hint_has_extra_fields')
    return data


def select_group(profile, *, role, round_key='', recruitment='intern'):
    """First matching enabled group, most specific first; None with a reason."""
    if not profile:
        return None, 'profile_missing'
    groups = profile.get('groups') or {}
    for key in (f'{role}|{round_key}|{recruitment}', f'{role}||{recruitment}', f'{role}||'):
        group = groups.get(key) or {}
        if group.get('enabled'):
            return key, group
    return None, 'profile_missing'


def compact_hints(group, *, limit=MAX_HINTS):
    """At most three compact hints: style, applicability and profile version only."""
    hints = []
    for hint in (group or {}).get('hints') or ():
        hints.append({'style': hint.get('style'), 'applies_when': hint.get('applies_when'),
                      'version': hint.get('version')})
        if len(hints) >= limit:
            break
    return hints


def carrier_for(scope):
    """Which material carries the question: the resume, or the JD scenario.

    A goal without a resume but with a real JD still has material to ground a
    technical scenario; only when neither exists is there nothing to carry it.
    """
    if scope.get('facts') or scope.get('draft_id'):
        return 'resume'
    target = scope.get('target') or {}
    text = (target.get('requirements') or target.get('text') or target.get('direction')
            or (scope.get('question_basis') or {}).get('text') or '')
    return 'jd_scenario' if str(text).strip() else None


def reason_for(mode, *, group, scope):
    """The first fallback that applies, or '' when the suggestion is active."""
    if mode == 'off':
        return 'disabled'
    if not group:
        return 'profile_missing'
    if (scope.get('jd_coverage') and any((row.get('asked_count') or 0) == 0
                                         and row.get('importance') == 'core'
                                         for row in scope['jd_coverage'])):
        return 'core_gap_priority'
    if scope.get('experience_selection') or scope.get('strict_scope'):
        return 'strict_scope'
    if carrier_for(scope) is None:
        return 'no_resume_fallback'
    remaining = ((scope.get('policy') or {}).get('max_questions') or 0) - len(scope.get('question_history') or ())
    if remaining <= 1:
        return 'budget_tight'
    return ''


def shadow_ranking(scope, candidates):
    """Suggestion only: annotate candidates, never reorder them."""
    mode = scope.get('style_profile_mode', 'off')
    block = scope.get('style_profile') or {}
    group = block.get('group') or None
    reason = block.get('fallback') or reason_for(mode, group=group, scope=scope)
    hints = {hint.get('style') for hint in block.get('hints') or ()}
    return [{'id': item, 'style_match': bool(hints), 'fallback': reason or None}
            for item in candidates]


def shadow_followup(scope, templates):
    """One template suggestion for the current answer, or None with a reason."""
    block = scope.get('style_profile') or {}
    if scope.get('style_profile_mode', 'off') not in ('shadow', 'on') or not block.get('group'):
        return None
    answer = scope.get('answer') or {}
    text = answer.get('text') or ''
    if not text:
        return None
    for template in templates or ():
        if any(word in text for word in template.get('requires_answer_cue') or ()):
            return {'template': template.get('id'), 'next_styles': template.get('next_styles'),
                    'version': block.get('version')}
    return None

# How a hinted question style can be recognised in a frozen question text. The pack has
# no style field, so the mapping is explicit and auditable content, not a model call.
STYLE_KEYWORDS = {
    'failure_boundary': ('故障', '失败', '超时', '异常', '回滚'),
    'verification': ('验证', '测试', '指标', '监控', '对账'),
    'solution_compare': ('对比', '方案', '选型', '取舍'),
    'implementation': ('实现', '代码', '接口', '事务'),
    'basics': ('原理', '为什么', '区别'),
    'troubleshooting': ('排查', '定位', '日志'),
    'extension_performance': ('规模', '峰值', '性能', '并发'),
}


def matching_styles(text, hints):
    """Hinted styles whose keywords occur in the question text."""
    lowered = text or ''
    return sorted(str(hint.get('style')) for hint in hints or ()
                  if any(word in lowered for word in STYLE_KEYWORDS.get(hint.get('style'), ())))


def apply_style_weight(scope, ranked):
    """`on` only: a stable tie-break inside one priority group; never changes eligibility.

    ``ranked`` is the existing ranked list (each item carries ``requirement_id`` and
    ``tier``). The group is (requirement_id, tier) and the groups keep their original
    block order, so a JD core gap or a source tier can never be overtaken.
    """
    if scope.get('style_profile_mode') != 'on':
        return ranked
    hints = (scope.get('style_profile') or {}).get('hints') or []
    if not hints:
        return ranked
    topics = (scope.get('pack') or {}).get('topics') or {}
    position = {}
    for index, item in enumerate(ranked):
        position.setdefault((item.get('requirement_id'), item.get('tier')), index)

    def weight(item):
        topic = topics.get(item.get('id')) or {}
        text = topic.get('base') or topic.get('title') or ''
        return 0 if matching_styles(text, hints) else 1

    return sorted(ranked, key=lambda item: (
        position[(item.get('requirement_id'), item.get('tier'))], weight(item)))