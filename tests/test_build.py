"""What the workflows, the packages and the page's own settings must go on saying. zizmor and actionlint (ci.yml) know
the general rules of workflows; these are this project's."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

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


def test_what_builds_the_engine_on_a_users_computer_is_pinned():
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
