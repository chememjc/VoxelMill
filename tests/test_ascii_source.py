"""ASCII rules for source code and documentation (see scripts/check_ascii.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_ascii", ROOT / "scripts" / "check_ascii.py")
check_ascii = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_ascii)

REASON = "swept after the union cleanup work"

EXCLUDED_CODE = {
    "src/voxelmill/union_cleanup.py",
    "tests/test_union_cleanup.py",
    "src/voxelmill/pipeline.py",
    "src/voxelmill/reslice.py",
    "src/voxelmill/config.py",
    "src/voxelmill/settings_schema.py",
    "src/voxelmill/versioning.py",
}
EXCLUDED_DOCS = {
    "docs/configuration.md": REASON,
    "fixtures/shapes/README.md": "fixtures/ is not swept by the ASCII pass",
    "packaging/release-notes.md": "release notes are written by the orchestrator",
}


def _params(paths, excluded):
    reasons = excluded if isinstance(excluded, dict) else {p: REASON for p in excluded}
    return [
        pytest.param(p, marks=pytest.mark.xfail(strict=False, reason=reasons[p]))
        if p in reasons else p
        for p in paths
    ]


CODE_FILES = check_ascii.code_files()
DOC_FILES = [p for p in check_ascii.doc_files()
             if not p.startswith("licenses/")]


def test_code_scope_is_nonempty():
    assert len(CODE_FILES) > 100
    assert "src/voxelmill/cli.py" in CODE_FILES


@pytest.mark.parametrize("rel", _params(CODE_FILES, EXCLUDED_CODE))
def test_code_comments_docstrings_and_identifiers_are_ascii(rel):
    problems = check_ascii.check_file(ROOT / rel)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("rel", _params(DOC_FILES, EXCLUDED_DOCS))
def test_docs_have_no_em_dash_ellipsis_or_curly_quotes(rel):
    problems = check_ascii.doc_violations(rel, (ROOT / rel).read_text(encoding="utf-8"))
    assert not problems, "\n".join(problems)


def test_allowlist_is_ascii_json_and_matches_scope():
    allow = check_ascii.load_allowlist()
    assert allow, "tests/data/ascii_allowlist.json is empty or missing"
    raw = check_ascii.ALLOWLIST_PATH.read_bytes()
    assert all(b < 128 for b in raw)
    assert set(allow) <= set(CODE_FILES)


def test_script_itself_is_ascii():
    raw = (ROOT / "scripts" / "check_ascii.py").read_bytes()
    assert all(b < 128 for b in raw)


def test_fix_rules_on_docs():
    text = "a\u2014b \u2026 \u201cq\u201d 1\u20135 x\u2013y 0.6.1\u20130.6.4"
    fixed = check_ascii.doc_fix_text(text)
    assert fixed == 'a--b ... "q" 1\u20135 x--y 0.6.1\u20130.6.4'


def test_fix_rules_on_code_text():
    assert check_ascii._translate("45\u00b0 \u2192 x\u00d7y \u00b1 \u2264", check_ascii.CODE_TABLE) \
        == "45 deg -> xxy +/- <="


def test_diff_mode_flags_only_added_lines(tmp_path):
    diff = (
        "diff --git a/src/voxelmill/x.py b/src/voxelmill/x.py\n"
        "--- a/src/voxelmill/x.py\n"
        "+++ b/src/voxelmill/x.py\n"
        "@@ -1,2 +1,3 @@\n"
        " keep = 1\n"
        "-old \u2014 gone\n"
        "+new \u2014 added\n"
        " tail = 2\n"
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -5 +5 @@\n"
        "-plain\n"
        "+fancy \u201cquote\u201d\n"
    )
    found = check_ascii.diff_check(diff)
    assert any(line.startswith("src/voxelmill/x.py:2:") for line in found)
    assert any(line.startswith("README.md:5:") for line in found)
    assert not any(line.startswith("src/voxelmill/x.py:1:") for line in found)


def test_message_mode_rejects_non_ascii(tmp_path):
    good = tmp_path / "good.txt"
    good.write_text("Fix the thing\n\nBody text.\n", encoding="utf-8")
    bad = tmp_path / "bad.txt"
    bad.write_text("Fix the thing \u2014 quickly\n", encoding="utf-8")
    assert check_ascii.message_check(good) == []
    assert len(check_ascii.message_check(bad)) == 1
