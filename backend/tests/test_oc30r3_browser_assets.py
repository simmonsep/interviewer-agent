"""Static contract for the OC-30R3 Node pieces; runs without Node (trusted side runs the real file).

The lookup itself is exercised by ``node apps/web/tests/browser-lookup.test.cjs`` (trusted
Node 24).  Here we only guard the properties that made the old file fail or go quiet:
the cache root derived from the reported Chromium path, the two Linux shell layouts, and a
fake-module registry that resolves to a real file.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOOKUP = ROOT / 'apps/web/tests/browser.cjs'
TEST = ROOT / 'apps/web/tests/browser-lookup.test.cjs'
SCRIPT = ROOT / 'apps/web/tests/oc18-materials-surface.mts'


def test_cache_root_is_three_levels_above_the_reported_binary():
    source = LOOKUP.read_text(encoding='utf-8')
    # <root>/chromium-<rev>/<os-bundle>/<binary> -> dirname three times is <root>.
    assert source.count('dirname(') >= 3, 'the root is three directory levels above the binary'
    assert 'found.push(dirname(dirname(fullPath)))' not in source


def test_both_linux_shell_layouts_are_offered():
    source = LOOKUP.read_text(encoding='utf-8')
    assert 'chrome-linux64' in source
    assert 'chrome-headless-shell-linux64' in source


def test_registry_returns_a_file_path_not_a_bare_name():
    source = TEST.read_text(encoding='utf-8')
    assert "if (request === '@playwright/test') return fake;" in source
    assert "return join(__dirname, '@playwright/test');" not in source
    # The fake is written with an extension and registered under that same path.
    assert "'__fake_playwright_module.cjs'" in source


def test_materials_surface_waits_for_banks_and_covers_the_artifact_route():
    source = SCRIPT.read_text(encoding='utf-8')
    # The bank list is async: retry instead of a first synchronous count().
    assert 'await expect.poll(() => builtin.count()' in source
    assert 'const count()).toBeGreaterThanOrEqual(3);\n  expect(' not in source
    # The Agent artifacts 题库 row lands on 面试资料, never on 材料与简历.
    assert "await expect(page.getByTestId('materials-pane')).toBeHidden();" in source
    assert "'artifact_bank_route'" in source


def test_materials_surface_defaults_to_gitignored_test_results_and_keeps_override():
    source = SCRIPT.read_text(encoding='utf-8')
    assert 'docs/records' not in source
    assert 'opencode-sandbox' not in source
    assert "process.env.OC18_OUTPUT ?? join(root, 'test-results/oc18-materials-surface')" in source
