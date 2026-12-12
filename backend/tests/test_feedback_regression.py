"""Feedback resolution uses actual test outcomes, including the failing before case."""
import json

import pytest
from scripts.close_report_feedback import close_feedback


@pytest.mark.parametrize("problem", ["no_red", "skip", "same_test", "no_neighbor", "error", None])
def test_feedback_needs_three_passing_cases_and_an_original_assertion(tmp_path, problem):
    meta = tmp_path / "test.txt.meta.json"
    original = {"context": {"feedback_id": "synthetic"}, "status": "new"}
    meta.write_text(json.dumps(original))
    old = tmp_path / "before.xml"
    new = tmp_path / "after.xml"
    fail = "" if problem == "no_red" else "<failure/>"
    old.write_text(f'<testsuite><testcase classname="c" name="bug">{fail}</testcase></testsuite>')
    result = {"skip": "<skipped/>", "error": "<error/>"}.get(problem, "")
    new.write_text(
        '<testsuite><testcase classname="c" name="bug"/>'
        f'<testcase classname="c" name="control">{result}</testcase>'
        '<testcase classname="c" name="neighbor"/></testsuite>'
    )
    other = {"same_test": "bug", "no_neighbor": "absent"}.get(problem, "neighbor")
    args = (meta, old, new, "c::bug", "c::control", "c::" + other)
    if problem:
        with pytest.raises(ValueError):
            close_feedback(*args)
        assert json.loads(meta.read_text()) == original
    else:
        close_feedback(*args)
        record = json.loads(meta.read_text())
        assert record["status"] == "resolved"
        assert record["context"]["regression_case"]["neighbor"] == "c::neighbor"
        with pytest.raises(ValueError):
            close_feedback(*args)
