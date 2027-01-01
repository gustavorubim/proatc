"""The guides say what is there. Whoever works on this next, person or agent, starts from them (AGENTS.md)."""

import argparse
import re
import subprocess
from pathlib import Path

import pytest

from proatc import cli

ROOT = Path(__file__).resolve().parents[1]
GUIDES = [ROOT / name for name in ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "README.md")] + sorted(
    (ROOT / "docs").rglob("*.md")
)
TEXT = {path: path.read_text(encoding="utf-8") for path in GUIDES if path.is_file() and not path.name.startswith("plan")}
DEVELOPMENT = TEXT[ROOT / "docs" / "development.md"]
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
# Made when the app runs, or by the person: named in the guides and not in the repository.
MADE = {"config.toml", "settings.json", "settings.copy.json", "version.json", "callsigns.json", "sound-check.json", "latest.yml"}


def files_here() -> set[str]:
    """Every file that is the project's, by its path."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return {name for name in listed.stdout.splitlines() if (ROOT / name).is_file()}


def anchors(text: str) -> set[str]:
    """The names GitHub gives a page's headings."""
    titles = re.findall(r"^#+ (.+)$", text, re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-") for title in titles}


def commands() -> set[str]:
    """What `proatc` can be asked to do."""
    found: set[str] = set()

    def parsed(parser, *_):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                found.update(action.choices)
        raise SystemExit

    with pytest.MonkeyPatch.context() as patch, pytest.raises(SystemExit):
        patch.setattr(argparse.ArgumentParser, "parse_args", parsed)
        cli.main()
    return found


def test_claude_code_reads_the_same_guide_as_every_other_agent():
    assert TEXT[ROOT / "CLAUDE.md"].split() == ["@AGENTS.md"]


def test_every_part_of_the_engine_is_in_the_development_guide():
    named = set(re.findall(r"\b(\w+\.py)\b", DEVELOPMENT))
    missing = {path.name for path in (ROOT / "src" / "proatc").glob("*.py")} - named - {"__init__.py"}
    assert not missing, f"say in docs/development.md, 'Layout', what these are for: {sorted(missing)}"


def test_every_file_named_in_the_guides_is_there():
    there = {Path(name).name for name in files_here()} | MADE
    for path, text in TEXT.items():
        named = re.findall(r"`[\w./-]*?([\w.-]+\.(?:py|tsx?|mjs|css|ya?ml|toml|json))`", text)
        assert not set(named) - there, f"{path.name} names files that are gone: {sorted(set(named) - there)}"


def test_every_link_in_the_guides_leads_somewhere():
    for path, text in TEXT.items():
        for link in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"[a-z]+:", link):
                continue
            file, _, heading = link.partition("#")
            target = (path.parent / file.partition("?")[0]).resolve() if file else path
            assert target.exists(), f"{path.name}: {link}"
            if heading:
                assert heading in anchors(target.read_text(encoding="utf-8")), f"{path.name}: no heading for {link}"


def test_every_command_is_in_the_guides_and_every_one_named_is_there():
    there, text = commands(), "\n".join(TEXT.values())
    assert len(there) > 20
    assert not {name for name in there if not re.search(rf"(proatc |`){name}\b", text)}, "a command no guide tells of"
    assert set(re.findall(r"uv run proatc ([a-z][a-z-]*)", text)) <= there


def test_every_npm_command_named_is_there():
    import json

    scripts = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert set(re.findall(r"npm run (?:-s )?([a-z][\w:-]*)", "\n".join(TEXT.values()))) <= set(scripts)


def test_every_switch_of_the_environment_is_in_the_development_guide():
    used = set()
    for name in files_here():
        if name.startswith(("src/", "scripts/", "tests/")) and name.endswith((".py", ".ts", ".tsx", ".mjs")):
            used |= set(re.findall(r"\bPROATC_[A-Z_]*[A-Z]\b", (ROOT / name).read_text(encoding="utf-8")))
    assert not used - set(re.findall(r"PROATC_[A-Z_]+", DEVELOPMENT))


def test_the_checks_named_are_those_that_run_on_a_pull_request():
    """A pull request written with another version of a tool fails there and not here."""
    for tool in ("ruff", "mypy"):
        runs = set(re.findall(rf"{tool}@([\d.]+\d)", WORKFLOW))
        named = set(re.findall(rf"{tool}@([\d.]+\d)", "\n".join(TEXT.values())))
        assert len(runs) == 1 and named == runs, f"{tool}: {named} in the guides, {runs} in ci.yml"


def test_the_app_can_be_tried_without_x_plane(tmp_path, monkeypatch):
    """`python -m tests.try_app`: the page's buttons are answered, and nothing goes out on the network."""
    from .try_app import open_app
    from .whole_app import soon

    app = open_app(tmp_path, monkeypatch, plan=True)
    try:
        said = []
        monkeypatch.setattr(app.session, "emit", said.append)
        from proatc.intents import Intent

        assert app.session.submit("Radio check", Intent("radio_check"), "Radio check")
        assert soon(lambda: any(message.get("type") == "atc" and message["station"] == "Westfield Delivery" for message in said))
    finally:
        app.close()
