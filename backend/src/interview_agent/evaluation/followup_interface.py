"""Verify an isolated decision-interface projection on archived answer prefixes."""

import argparse
import asyncio
import json
from pathlib import Path

from interview_agent.api.__main__ import selector_loop
from interview_agent.interviews.followups import ADAPTIVE_VERSION

from .followup_prompt import pop_wire_choices, replay, scope_for
from .gepa_paired_holdout import load_holdout
from .reviews import item_hash


async def compare(case, oracle):
    bodies = []
    scope = scope_for(case)
    baseline, changed = [
        await replay(scope, oracle, ADAPTIVE_VERSION, capture_first=bodies.append,
                     show_decision_choices=enabled)
        for enabled in (False, True)
    ]
    options = [pop_wire_choices(body) for body in bodies]
    if options[0] is not None or item_hash(bodies[0]) != item_hash(bodies[1]):
        raise ValueError('followup_interface_outside_projection_drift')
    if baseline['action'] != changed['action'] or baseline['question'] != changed['question']:
        raise ValueError('followup_interface_scripted_action_changed')
    return {'case': case['id'], 'choices': options[1], 'same_other_wire': True,
            'baseline_bytes': baseline['request_bytes'][0], 'experimental_bytes': changed['request_bytes'][0],
            'baseline': baseline, 'experimental': changed}


async def evaluate(cases):
    rows = []
    for case in cases:
        row = await compare(case, {'fixture': 'registered'})
        if row['choices'] is None:
            raise ValueError('followup_interface_projection_missing')
        rows.append(row)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    plan = load_holdout(args.plan)
    rows = asyncio.run(evaluate(plan['cases']), loop_factory=selector_loop)
    args.out.mkdir(parents=True, exist_ok=False)
    report = {'cases': rows, 'model_http': 0, 'cost_nano': 0, 'measurement': 'offline_interface_only'}
    (args.out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps([{'case': row['case'], 'extra_bytes': row['experimental_bytes'] - row['baseline_bytes'],
                       'quotes': next(choice['clue_quotes'] for choice in row['choices']
                                      if choice['kind'] == 'answer_followup')}
                      for row in rows], ensure_ascii=False))


if __name__ == '__main__':
    main()
