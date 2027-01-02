"""What the workflows, the packages and the page's own settings must go on saying. zizmor and actionlint (ci.yml) know
the general rules of workflows; these are this project's."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from proatc.battery import chosen

ROOT = Path(__file__).parents[1]
WORKFLOWS = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in (ROOT / ".github/workflows").glob("*.yml")}
JOBS = [(name, job, found) for name, flow in WORKFLOWS.items() for job, found in flow["jobs"].items()]

# What brings in and runs code from npm or PyPI.
RUNS_PACKAGES = re.compile(r"\b(npm|npx|yarn|pnpm)\b|\buvx?\b|\bpip3?\b")
# What a program that was let in must not be able to change.
RELEASE = ("contents", "packages", "id-token", "actions", "attestations")


def steps(job: dict) -> str:
    """The commands of a job, without what they only say."""
    return re.sub(r"\becho .*", "", "\n".join(step.get("run", "") for step in job.get("steps", [])))


@pytest.mark.parametrize(("flow", "name", "job"), JOBS, ids=[f"{flow}:{name}" for flow, name, _ in JOBS])
def test_a_job_that_can_change_a_release_runs_no_packages(flow, name, job):
    rights = job.get("permissions", WORKFLOWS[flow].get("permissions"))
    assert rights is not None, "say what this job may do: without it, it may do whatever the repository's settings say"
    writes = [right for right in RELEASE if rights == "write-all" or (isinstance(rights, dict) and rights.get(right) == "write")]
    assert not (writes and RUNS_PACKAGES.search(steps(job))), f"may write {writes}, and runs what npm or PyPI give it"


def test_every_check_is_one_that_must_pass():
    """`ci-ok` is the one check the repository asks for: a job it does not wait for can fail unseen."""
    jobs = WORKFLOWS["ci.yml"]["jobs"]
    others = set(jobs) - {"ci-ok"}
    assert set(jobs["ci-ok"]["needs"]) == others
    asked = str(jobs["ci-ok"]["steps"][0]["env"])
    assert {name for name in others if f"needs.{name}.result" in asked} == others


def test_the_checks_can_pass_while_github_has_no_mac_to_give():
    """For days no pull request could pass: each system's list has to have one without macOS."""
    for name, job in WORKFLOWS["ci.yml"]["jobs"].items():
        systems = json.dumps([job.get("strategy"), job["runs-on"]])
        assert "macos" not in systems or "vars.SKIP_MACOS_CHECKS == 'true' &&" in systems, name


def test_what_builds_the_engine_wheel_is_pinned():
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    tools = settings["build-system"]["requires"] + settings["tool"]["uv"].get("build-constraint-dependencies", [])
    assert all(re.fullmatch(r"[\w.-]+==[\w.]+", tool) for tool in tools), tools
    # What hatchling itself needs, by name: only these are pinned with it.
    assert {tool.split("==")[0] for tool in tools} >= {"hatchling", "packaging", "pathspec", "pluggy", "trove-classifiers"}


def test_the_pages_policy_lets_nothing_in_from_outside():
    page = (ROOT / "src/renderer/index.html").read_text(encoding="utf-8")
    found = re.search(r'Content-Security-Policy"\s+content="([^"]+)"', page)
    assert found
    policy = {name: rest for name, *rest in (part.split() for part in found[1].split(";") if part.strip())}
    assert policy["default-src"] == ["'self'"]
    assert policy["script-src"] == ["'self'"]
    # Not covered by default-src: without a line of their own anything goes.
    for name in ("base-uri", "form-action", "object-src"):
        assert policy.get(name) == ["'none'"], name
    outside = [where for rest in policy.values() for where in rest if re.search(r"https?:|\*(?!$)|^\*$|unsafe-eval", where)]
    assert not outside


def css_rules(text: str) -> list[tuple[str, dict[str, str]]]:
    """(selector, what it sets) of a stylesheet, those inside @media with them."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules = re.findall(r"([^{};]+)\{([^{}]*)\}", text)
    return [(name.strip(), dict(re.findall(r"([\w-]+)\s*:\s*([^;]+);", inside + ";"))) for name, inside in rules]


STYLES = css_rules((ROOT / "src/renderer/src/styles.css").read_text(encoding="utf-8"))


def test_what_is_taken_hold_of_does_not_move_the_window():
    """The radio bar is moved by whatever says nothing else: its sides moved it instead of making it wider."""
    held = [(name, sets) for name, sets in STYLES if re.search(r"resize|grab", sets.get("cursor", "")) or "touch-action" in sets]
    assert held
    moves = [name for name, sets in held if name.startswith(".bar") and sets.get("-webkit-app-region") != "no-drag"]
    assert not moves, "the window's own drag takes the pointer from these: -webkit-app-region: no-drag"


# ---- a release --------------------------------------------------------------------------------------------------------


def script() -> Any:
    """scripts/verify_release.py, which is no module of the program."""
    found = importlib.util.spec_from_file_location("verify_release", ROOT / "scripts" / "verify_release.py")
    assert found is not None and found.loader is not None
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


def test_no_release_without_real_airports():
    """The mark that `verify_release.py` leaves is the one that is asked for, and nothing is built or attached without it.
    A job that is not run because the one before it failed counts as "skipped": that alone must not let the next one on."""
    jobs = WORKFLOWS["release.yml"]["jobs"]
    assert f'.context == "{script().CONTEXT}"' in steps(jobs["verified"]) and script().ENGINE in steps(jobs["verified"])
    assert "verified" in jobs["draft"]["needs"] and "verified" in jobs["build"]["needs"]
    assert "needs.verified.result" in jobs["build"]["if"]
    assert jobs["verified"]["if"] == jobs["draft"]["if"]  # a rehearsal needs neither


def test_the_real_flights_are_compared_with_their_own(tmp_path):
    """Flights of other data, or sweeps that are not there, are flown again and not taken for a comparison."""
    module = script()
    names = [sweep.name for sweep in chosen("climb,full-1")]
    for name in names:
        (tmp_path / f"{name}.jsonl").write_text("", encoding="utf-8")
    assert not module.complete(tmp_path, "climb,full-1", "a")
    (tmp_path / "data.txt").write_text("a\n", encoding="utf-8")
    assert module.complete(tmp_path, "climb,full-1", "a")
    assert not module.complete(tmp_path, "climb,full-1", "b") and not module.complete(tmp_path, "climb,full-1,stream", "a")

    def rows(**more: int) -> None:
        (tmp_path / "battery.json").write_text(json.dumps([{"flights": 100, "both": 100, "worse": 0, **more}]), encoding="utf-8")

    rows(worse=2)
    assert module.worse(tmp_path) == 2
    for nothing_compared in ({"both": 3}, {"both": 0}):
        rows(**nothing_compared)
        with pytest.raises(SystemExit):
            module.worse(tmp_path)


def test_a_release_without_kept_flights_says_so(tmp_path, monkeypatch, capsys):
    """`journals check` with nothing to check is content: here that is not enough, and everything else being right."""
    module, marked = script(), []
    monkeypatch.setenv("PROATC_HOME", str(tmp_path))
    monkeypatch.setattr(module, "git", lambda *args, **_: "" if args[0] == "status" else "abc")
    for name, answer in (
        ("sim_runs", False), ("last_release", "v1.0.0"), ("data_mark", "a"), ("proatc", 0), ("complete", True), ("fly", 0), ("worse", 0),
        ("replayed", ["roger"]), ("release", contextlib.nullcontext(tmp_path)),
    ):  # fmt: skip
        monkeypatch.setattr(module, name, lambda *_, answer=answer, **__: answer)
    monkeypatch.setattr(module, "mark_commit", marked.append)
    monkeypatch.setattr("sys.argv", ["verify_release.py"])
    assert module.main() == 1 and not marked and "no kept flights" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["verify_release.py", "--without-kept"])
    assert module.main() == 0 and marked == ["No flight is worse than in v1.0.0; no kept flights there"]
    (tmp_path / "logs" / "regression").mkdir(parents=True)
    (tmp_path / "logs" / "regression" / "one.accepted.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["verify_release.py"])
    assert module.main() == 0 and marked[-1] == "No flight is worse than in v1.0.0"
    # Another answer than the last release's is shown and stops it, until somebody says why it is right.
    monkeypatch.setattr(module, "replayed", lambda source: ["roger" if source == tmp_path else "stand by"])
    assert module.main() == 1 and len(marked) == 2 and "+stand by" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["verify_release.py", "--accept", "asked for"])
    assert module.main() == 0 and marked.pop() == (
        "No flight is worse than in v1.0.0; kept flights are answered otherwise, accepted: asked for"
    )
    monkeypatch.setattr("sys.argv", ["verify_release.py"])
    monkeypatch.setattr(module, "worse", lambda *_: 3)
    assert module.main() == 1 and len(marked) == 2


def test_every_sweep_a_release_flies_is_one_there_is():
    for name in script().SWEEPS.split(","):
        assert [sweep.name for sweep in chosen(name)] == [name]
