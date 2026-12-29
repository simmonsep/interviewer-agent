"""v1.0-2B: the unified suite report and its baseline regression gate."""
import json
from pathlib import Path

from interview_agent.evaluation import suite_report

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / 'benchmarks/eval-baseline-v1.0.json'


def test_json_and_markdown_reports_cover_the_three_groups(tmp_path):
    out_json, out_md = tmp_path / 'suite.json', tmp_path / 'suite.md'
    assert suite_report.main(['--json-out', str(out_json), '--md-out', str(out_md)]) == 0
    report = json.loads(out_json.read_text(encoding='utf-8'))
    assert report['schema_version'] == 'eval-suite-v1'
    assert report['agent_metrics']['cases'] == 64
    assert set(report['retrieval_recall']) == {'R0', 'R1', 'R2'}
    assert report['retrieval_recall']['R2']['zero_relevant_triggered'] == 0
    prompts = report['prompts']
    assert len(prompts) == 5
    assert all(len(item['sha256']) == 12 for item in prompts)
    text = out_md.read_text(encoding='utf-8')
    assert 'R2 recall@5' in text and 'Prompt 版本' in text
    assert all(item['prompt_id'] in text for item in prompts)


def test_the_locked_baseline_passes_the_gate(tmp_path):
    assert BASELINE.is_file()
    # No path of any machine may enter the baseline (a separator would be the first sign).
    assert '/' not in BASELINE.read_text(encoding='utf-8')
    out = tmp_path / 'current.json'
    assert suite_report.main(['--json-out', str(out), '--compare', str(BASELINE),
                              '--fail-on-regression']) == 0
    diff = json.loads(out.read_text(encoding='utf-8'))['diff']
    assert diff['passed'] is True and diff['regressions'] == []


def _regressed(tmp_path, mutate):
    baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
    mutate(baseline)
    path = tmp_path / 'regressed.json'
    path.write_text(json.dumps(baseline, ensure_ascii=False), encoding='utf-8')
    return path


def test_a_lowered_metric_fails_the_gate_and_names_it(tmp_path, capsys):
    # The current run is fixed; raising the recorded baseline makes it a regression.
    def raise_baseline(report):
        report['agent_metrics']['tool_selection']['accuracy'] = 0.99
    path = _regressed(tmp_path, raise_baseline)
    assert suite_report.main(['--compare', str(path), '--fail-on-regression']) == 1
    out = capsys.readouterr().out
    assert 'FAIL' in out and 'agent_metrics.tool_selection.accuracy' in out
    # Without the flag the same regression is reported but not fatal.
    assert suite_report.main(['--compare', str(path)]) == 0


def test_a_non_zero_zero_relevant_trigger_is_a_hard_failure():
    baseline = {'retrieval_recall': {'R2': {'zero_relevant_triggered': 0}}}
    report = {'retrieval_recall': {'R2': {'zero_relevant_triggered': 1}}}
    diff = suite_report.compare(baseline, report)
    assert diff['passed'] is False
    assert any(row['metric'] == 'retrieval_recall.R2.zero_relevant_triggered'
               for row in diff['regressions'])


def test_a_lowered_retrieval_metric_also_fails(tmp_path):
    def raise_baseline(report):
        report['retrieval_recall']['R2']['ndcg@5'] = 0.99
    path = _regressed(tmp_path, raise_baseline)
    assert suite_report.main(['--compare', str(path), '--fail-on-regression']) == 1
