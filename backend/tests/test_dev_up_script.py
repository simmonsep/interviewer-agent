"""Offline tests of the dev-up launcher: plan, modes, missing config, provider validation."""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'dev-up.py'
SPEC = importlib.util.spec_from_file_location('dev_up', SCRIPT)
dev_up = importlib.util.module_from_spec(SPEC)
# dataclasses resolves its own module through sys.modules while the file executes.
sys.modules[SPEC.name] = dev_up
SPEC.loader.exec_module(dev_up)


def make_root(tmp_path):
    (tmp_path / '.private/postgres').mkdir(parents=True)
    (tmp_path / '.private/redis').mkdir(parents=True)
    (tmp_path / '.private/postgres/app.json').write_text('{}', encoding='utf-8')
    (tmp_path / '.private/redis/worker.json').write_text('{}', encoding='utf-8')
    return tmp_path


def test_dry_run_lists_the_core_processes(tmp_path, capsys):
    root = make_root(tmp_path)
    plan = dev_up.build_plan(root=root, pnpm=['pnpm'])
    assert [process.name for process in plan] == ['api', 'web', 'prep', 'interview']
    assert plan[0].command[1:3] == ['-m', 'interview_agent.api']
    assert dev_up.main(['--dry-run', '--root', str(root)]) == 0
    out = capsys.readouterr().out
    assert '[dry-run] api:' in out and '[dry-run] web:' in out
    assert '[dry-run] prep:' in out and '[dry-run] interview:' in out


def test_all_workers_and_no_web(tmp_path):
    root = make_root(tmp_path)
    names = [process.name for process in dev_up.build_plan(root=root, all_workers=True,
                                                           web=False)]
    assert names == ['api', 'prep', 'interview', 'career', 'materials', 'research']


def test_missing_config_prints_two_lines_and_exits_fast(tmp_path, capsys):
    assert dev_up.main(['--dry-run', '--root', str(tmp_path)]) == 2
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 2
    assert 'app.json' in lines[0] and 'worker.json' in lines[0]


def test_provider_validation_rejects_unknown_values():
    with pytest.raises(SystemExit) as caught:
        dev_up.main(['--provider', 'sometimes', '--dry-run'])
    assert caught.value.code == 2


def test_the_live_banner_warns_about_cost_and_scripted_does_not():
    live = dev_up.banner('live', [])
    scripted = dev_up.banner('scripted', [])
    assert 'live' in live and '费用' in live
    assert 'scripted' in scripted and '不调用付费模型' in scripted
