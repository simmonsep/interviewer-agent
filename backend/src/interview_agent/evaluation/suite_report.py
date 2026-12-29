"""One offline evaluation report: agent metrics, RAG retrieval recall and prompt versions.

    python -m interview_agent.evaluation.suite_report \
        --compare benchmarks/eval-baseline-v1.0.json --fail-on-regression

Everything is deterministic and local: the agent metrics run over the synthetic case
set, the retrieval group runs the lexical arms (R0/R1/R2) over the frozen recall
benchmark, and the prompt group records the registered prompt fingerprints. The
baseline diff is a gate, not a score: a hard metric may never regress and the
zero-relevant trigger count must stay exactly zero.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCHEMA_VERSION = 'eval-suite-v1'
FLOAT_TOLERANCE = 1e-9
# (group path, direction) - "min" means higher is better, so a drop is a regression.
HARD_GATES = (
    ('agent_metrics.tool_selection.accuracy', 'min'),
    ('agent_metrics.tool_arguments.first_pass_accuracy', 'min'),
    ('agent_metrics.tool_arguments.post_repair_accuracy', 'min'),
    ('agent_metrics.tool_arguments.repair_recovery_rate', 'min'),
    ('agent_metrics.task_success.overall', 'min'),
    ('agent_metrics.faithfulness.overall_faithfulness', 'min'),
    ('retrieval_recall.R2.normalized_recall@5', 'min'),
    ('retrieval_recall.R2.ndcg@5', 'min'),
)
# A count that must be exactly zero, whatever the baseline says.
HARD_ZEROS = (('retrieval_recall.R2.zero_relevant_triggered',),)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def agent_metrics_group(root: Path) -> dict:
    from .agent_metrics import evaluate_cases, load_cases
    result = evaluate_cases(load_cases(root / 'benchmarks/agent-eval-v1.0/cases.jsonl'))
    return {'cases': result['cases'],
            'tool_selection': {key: result['tool_selection'][key]
                               for key in ('accuracy', 'wrong_tool_rate', 'redundant_call_rate')},
            'tool_arguments': {key: result['tool_arguments'][key]
                               for key in ('first_pass_accuracy', 'post_repair_accuracy',
                                           'repair_recovery_rate')},
            'task_success': {'overall': result['task_success']['overall'],
                             'by_scenario': {name: row['rate'] for name, row in
                                             result['task_success']['by_scenario'].items()}},
            'faithfulness': {key: result['faithfulness'][key]
                             for key in ('resume_grounding_rate', 'citation_grounding_rate',
                                         'overall_faithfulness')}}


def retrieval_recall_group(root: Path) -> dict:
    from .rag_ablation import run
    base = root / 'benchmarks/interview-recall-v0.2'
    read_lines = lambda name: [json.loads(line) for line in
                               (base / name).read_text(encoding='utf-8').splitlines() if line.strip()]
    report = run(read_lines('corpus.jsonl'), read_lines('queries.jsonl'),
                 json.loads((base / 'jds.json').read_text(encoding='utf-8')),
                 json.loads((base / 'aliases.json').read_text(encoding='utf-8')))
    keys = ('normalized_recall@5', 'ndcg@5', 'mrr@10', 'fp@5_per_k', 'zero_relevant_triggered')
    return {arm: {key: report['arms'][arm][key] for key in keys}
            for arm in ('R0', 'R1', 'R2') if arm in report['arms']}


def prompts_group() -> list:
    from interview_agent.prompts.registry import list_prompts
    return [{'prompt_id': spec.prompt_id, 'version': spec.version, 'sha256': spec.sha256,
             'description': spec.description} for spec in list_prompts()]


def build_report(root: Path | None = None) -> dict:
    root = Path(root) if root else repo_root()
    return {'schema_version': SCHEMA_VERSION,
            'agent_metrics': agent_metrics_group(root),
            'retrieval_recall': retrieval_recall_group(root),
            'prompts': prompts_group()}


def _lookup(report: dict, path: str):
    value = report
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _flatten(report: dict, prefix: str = '') -> dict:
    flat = {}
    for key, value in report.items():
        name = f'{prefix}{key}'
        if isinstance(value, dict):
            flat.update(_flatten(value, name + '.'))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            flat[name] = value
    return flat


def compare(baseline: dict, report: dict) -> dict:
    """Per-metric deltas plus the hard-gate verdict; no metric is invented."""
    base_flat, current_flat = _flatten(baseline), _flatten(report)
    deltas, regressions, missing = {}, [], []
    for key, before in base_flat.items():
        if key.startswith('prompts'):
            continue
        after = current_flat.get(key)
        if after is None:
            missing.append(key)
            continue
        deltas[key] = {'baseline': before, 'current': after, 'delta': round(after - before, 6)}
    for path, _direction in HARD_GATES:
        before, after = _lookup(baseline, path), _lookup(report, path)
        if before is None or after is None:
            continue
        if after < before - FLOAT_TOLERANCE:
            regressions.append({'metric': path, 'baseline': before, 'current': after,
                                'delta': round(after - before, 6)})
    for (path,) in HARD_ZEROS:
        value = _lookup(report, path)
        if value is not None and value != 0:
            regressions.append({'metric': path, 'baseline': 0, 'current': value,
                                'delta': value, 'rule': 'must_be_zero'})
    return {'passed': not regressions, 'deltas': deltas,
            'regressions': regressions, 'missing_in_current': missing}


def markdown(report: dict, diff: dict | None = None) -> str:
    agent = report['agent_metrics']
    lines = ['# 离线评测总表', '',
             '| 指标 | 值 |', '| --- | --- |',
             f"| Tool Selection accuracy | {agent['tool_selection']['accuracy']} |",
             f"| Tool Selection wrong / redundant | {agent['tool_selection']['wrong_tool_rate']} / {agent['tool_selection']['redundant_call_rate']} |",
             f"| Tool Arguments first-pass / post-repair / recovery | {agent['tool_arguments']['first_pass_accuracy']} / {agent['tool_arguments']['post_repair_accuracy']} / {agent['tool_arguments']['repair_recovery_rate']} |",
             f"| Task Success overall | {agent['task_success']['overall']} |",
             f"| Faithfulness overall | {agent['faithfulness']['overall_faithfulness']} |",
             f"| R2 recall@5 / ndcg@5 | {report['retrieval_recall']['R2']['normalized_recall@5']} / {report['retrieval_recall']['R2']['ndcg@5']} |",
             f"| R2 zero-relevant triggered | {report['retrieval_recall']['R2']['zero_relevant_triggered']} |",
             '', '## Prompt 版本', '',
             '| prompt_id | version | sha256 |', '| --- | --- | --- |',
             *[f"| {item['prompt_id']} | v{item['version']} | {item['sha256']} |"
               for item in report['prompts']], '']
    if diff is not None:
        lines += ['## Diff 门禁', '',
                  f"结论：**{'通过' if diff['passed'] else '未通过'}**", '',
                  '| 指标 | 基线 | 当前 | Delta |', '| --- | --- | --- | --- |']
        for key, row in sorted(diff['deltas'].items()):
            gate = any(key == path for path, _ in HARD_GATES)
            lines.append(f"| {key}{' (硬门禁)' if gate else ''} | {row['baseline']} | "
                         f"{row['current']} | {row['delta']:+} |")
        for row in diff['regressions']:
            lines.append(f"- 退化：{row['metric']} {row['baseline']} → {row['current']}")
        lines.append('')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--json-out', type=Path, default=None)
    parser.add_argument('--md-out', type=Path, default=None)
    parser.add_argument('--compare', type=Path, default=None)
    parser.add_argument('--fail-on-regression', action='store_true')
    parser.add_argument('--root', type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    report = build_report(args.root)
    diff = None
    if args.compare is not None:
        diff = compare(json.loads(args.compare.read_text(encoding='utf-8')), report)
    if args.json_out is not None:
        payload = {**report, **({'diff': diff} if diff is not None else {})}
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + '\n',
                                 encoding='utf-8')
    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(markdown(report, diff), encoding='utf-8')
    if diff is None:
        print(json.dumps({key: report[key] for key in ('schema_version', 'retrieval_recall')},
                         ensure_ascii=False))
        return 0
    print(f"diff: {'PASS' if diff['passed'] else 'FAIL'}")
    for row in diff['regressions']:
        print(f"  regression: {row['metric']} {row['baseline']} -> {row['current']}")
    if args.fail_on_regression and not diff['passed']:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
