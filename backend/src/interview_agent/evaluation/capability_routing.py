"""Second-stage capability routing: Wiki and static depth questions compete fairly.

All candidates go through one contract - stage fit, depth tier and constraint
compatibility - with no quota per origin. A Wiki question is never preferred for
being Wiki, and a static one is never preferred for being static:

- ``stage_fit``: the candidate's topic is in this stage's allowed set;
- ``depth_tier``: at least ``scenario`` (a claimed tier with no scenario content
  and no diagnostic goal does not bypass admission);
- ``constraint_compatible``: the stack and seniority premise fit this run.

Duplicates are recognised by the stable source id (a reworded or upgraded copy is
the same question) and by the normalized text. Ties break deterministically.
"""
from dataclasses import dataclass

TIER_RANK = {'definition': 0, 'scenario': 1, 'diagnostic': 2}
MIN_DEPTH = 'scenario'
SCENARIO_MARKERS = ('场景', '故障', '峰值', '取舍', '边界', '如果', '上线', '不一致')


@dataclass(frozen=True)
class Candidate:
    id: str
    origin: str                 # 'wiki' | 'static'
    topic_id: str
    depth_tier: str
    text: str
    source_id: str = ''
    diagnostic_goal: str = ''
    stack: tuple = ()
    seniority: str = 'intern'
    version: int = 1
    used_stage: str = ''


def normalize(text):
    return ' '.join((text or '').split()).casefold()


def stage_fit(candidate, context):
    return candidate.topic_id in set(context.get('allowed_topics') or ())


def constraint_compatible(candidate, context):
    stack = set(context.get('stack') or ())
    if candidate.stack and stack and not set(candidate.stack) & stack:
        return False
    if candidate.seniority == 'senior' and (context.get('seniority') or 'intern') == 'intern':
        return False
    return True


def has_depth_evidence(candidate):
    return (candidate.depth_tier in ('scenario', 'diagnostic')
            and (candidate.diagnostic_goal
                 or any(marker in (candidate.text or '') for marker in SCENARIO_MARKERS)))


def explain(candidate, context):
    """Why a candidate is or is not admissible (for the regression and the report)."""
    if not stage_fit(candidate, context):
        return 'not_stage_fit'
    if not constraint_compatible(candidate, context):
        return 'constraint_conflict'
    if candidate.origin == 'wiki' and candidate.used_stage and \
            candidate.used_stage in set(context.get('used_wiki_ids') or ()):
        return 'wiki_used_in_earlier_stage'
    if TIER_RANK.get(candidate.depth_tier, -1) < TIER_RANK[MIN_DEPTH]:
        return 'depth_tier_too_low'
    if not has_depth_evidence(candidate):
        return 'depth_metadata_unsubstantiated'
    return 'admitted'


def rank(candidates, context):
    """The fair bucket: admissible candidates sorted by tier, then a stable tie-break."""
    admitted = []
    for candidate in candidates:
        if explain(candidate, context) != 'admitted':
            continue
        admitted.append(candidate)
    # Duplicate: the same source id or the same normalized text keeps the newer version.
    kept = {}
    for candidate in admitted:
        # The same source with a different diagnostic goal is a variant, not a copy.
        key = (candidate.source_id or normalize(candidate.text), candidate.diagnostic_goal)
        current = kept.get(key)
        if current is None or candidate.version > current.version:
            kept[key] = candidate
    return sorted(kept.values(), key=lambda c: (-TIER_RANK[c.depth_tier], c.id))
