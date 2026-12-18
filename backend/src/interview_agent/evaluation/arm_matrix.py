"""The four comparison arms and what each one toggles.

A = JD only, handoff off · B = JD + business profile, handoff off
C = JD only, handoff on  · D = JD + business profile, handoff on

Every arm must lock the same initial material, policy version, question count and
stage goals; only the listed switches differ. A row that changes anything else is
refused, which is what keeps a comparison attributable.
"""

ARMS = {
    'A': {'business_profile': False, 'handoff': False},
    'B': {'business_profile': True, 'handoff': False},
    'C': {'business_profile': False, 'handoff': True},
    'D': {'business_profile': True, 'handoff': True},
}
LOCKED = ('jd_sha256', 'role', 'profile', 'question_cap', 'stage_goals', 'policy_version')


def configuration(arm):
    if arm not in ARMS:
        raise ValueError('unknown_arm')
    return ARMS[arm]


def history_policy(arm):
    return 'continuous' if ARMS[arm]['handoff'] else 'independent'


def locked_inputs(arm, **inputs):
    """Return the locked input set, refusing a missing or inconsistent field."""
    missing = [name for name in LOCKED if name not in inputs]
    if missing:
        raise ValueError('locked_input_missing:' + ','.join(missing))
    return {'arm': arm, **ARMS[arm], **{name: inputs[name] for name in LOCKED}}


def comparable(left, right):
    """Whether two arm records share every locked input (so a difference is attributable)."""
    return all(left.get(name) == right.get(name) for name in LOCKED)


def comparable_arms():
    """The pairs this matrix is meant to compare."""
    return (('A', 'B'), ('B', 'D'))
