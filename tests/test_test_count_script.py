"""scripts/test_count.py: parsing pytest's summary and checking a quoting file."""
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    'test_count_script', Path(__file__).resolve().parents[1] / 'scripts/test_count.py')
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)


def test_parse_collected_reads_both_summary_forms():
    assert script.parse_collected('x\n\n1679/1700 tests collected (21 deselected) in 3.2s\n') == 1679
    assert script.parse_collected('1 test collected in 0.1s') == 1
    assert script.parse_collected('nothing here') is None


def test_check_compares_only_marked_lines(tmp_path, capsys):
    note = tmp_path / 'handoff.md'
    note.write_text('Python 3.12 on 8 cores\n<!-- test-count --> 1,449 pass\n')
    assert script.check(note, 1449) == 0
    assert script.check(note, 1450) == 1
    assert 'quotes 1449' in capsys.readouterr().err


def test_check_fails_when_nothing_is_marked(tmp_path):
    note = tmp_path / 'handoff.md'
    note.write_text('1,449 pass\n')
    assert script.check(note, 1449) == 1
