"""That a run on GitHub in which tests are missing does not pass (`conftest.not_run`)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from .conftest import FEWEST, not_run


def test_a_run_with_everything_in_it_is_right():
    assert not_run(FEWEST, ["X-Plane is not installed here"], True) == []


@pytest.mark.parametrize(
    "passed, skipped, everything", [(FEWEST - 1, [], True), (FEWEST, ["not a git checkout"], True), (1, ["somehow"], False)]
)
def test_a_run_with_tests_missing_is_not(passed, skipped, everything):
    assert not_run(passed, skipped, everything)


@pytest.mark.parametrize("on_github, code", [("", 0), ("true", 1)])
def test_a_test_skipped_without_leave_fails_the_run(tmp_path, on_github, code):
    """The real thing, on a suite of one test that skips itself."""
    (tmp_path / "test_one.py").write_text("import pytest\ndef test_it():\n    pytest.skip('not today')\n", encoding="utf-8")
    found = {**os.environ, "GITHUB_ACTIONS": on_github, "PYTHONPATH": os.pathsep.join(sys.path)}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.conftest", "-p", "no:cacheprovider",
         "--basetemp", str(tmp_path / "its own"), str(tmp_path / "test_one.py")],
        cwd=os.path.dirname(os.path.dirname(__file__)), env=found, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert run.returncode == code, run.stdout + run.stderr
