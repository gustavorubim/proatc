"""What has to hold before a version is tagged, on a computer with X-Plane: `uv run python scripts/verify_release.py`.

The checks on GitHub have no X-Plane, and so no real airport. The faults that most needed one (a runway to cross that the
chart leads around, an approach that begins behind a hill) were found by flying hundreds of real airports, when somebody
remembered to. Here it is one command, and the release workflow asks for its result (`verified` in release.yml):

1. the kept flights are answered as by the last release (`proatc journals check`, with the one engine and with the other:
   what a person accepted may be many releases old, and then says what was changed since, not what this release changes);
2. the engine runs over real airports with nothing wrong (`proatc verify-data`);
3. no flight of the battery has a problem that it did not have in the last release (`proatc verify-battery --against`).
   The last release's own flights are flown first, from a worktree of its tag, if they are not there or X-Plane's data
   has changed since.

When all three hold, the commit is marked on GitHub: a commit status, with no word of what was flown. A flight that is
worse, or a kept one that is answered otherwise, for a good reason is accepted with `--accept "the reason"`, which goes
into the status. About an hour on a computer
with 24 threads; `--all` flies every sweep and takes three times as long.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = "src/proatc"  # what decides what is said: what is verified, and what may not change afterwards
CONTEXT = "Flown over real airports"
SWEEPS = "climb,full-1,stars-1,stream,mistakes-1,unusual-1"


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def home() -> Path:
    """Where the kept flights, the settings and the sweeps are: the repository's own folder, also from a worktree of it."""
    given = os.environ.get("PROATC_HOME")
    return Path(given) if given else Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).parent


def last_release() -> str:
    """The newest version tag that is not the commit itself."""
    here = set(git("tag", "--points-at", "HEAD").split())
    for tag in git("tag", "--merged", "HEAD", "--sort=-version:refname", "--list", "v*.*.*").split():
        if tag not in here and "-" not in tag:
            return tag
    raise SystemExit("There is no earlier release to compare with.")


def with_engine(source: Path) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(source), "PYTHONUTF8": "1", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


def proatc(*args: str, source: Path) -> int:
    """One of the engine's commands, run with the engine in `source`, its output shown as it comes."""
    return subprocess.run([sys.executable, "-m", "proatc.cli", *args], cwd=ROOT, env=with_engine(source), check=False).returncode


def replayed(source: Path) -> list[str]:
    """The kept flights as this engine answers them, beside what a person accepted."""
    done = subprocess.run(
        [sys.executable, "-m", "proatc.cli", "journals", "check"],
        cwd=ROOT, env=with_engine(source), capture_output=True, text=True, encoding="utf-8", check=False,
    )  # fmt: skip
    if done.returncode not in (0, 1) or "Traceback" in done.stderr or not done.stdout.strip():
        raise SystemExit(f"The kept flights could not be replayed: {done.stderr.strip()[-500:]}")
    return done.stdout.splitlines()


@contextlib.contextmanager
def release(tag: str) -> Iterator[Path]:
    """The source of a release, in a worktree of its own for as long as it is needed."""
    place = Path(tempfile.mkdtemp(prefix="proatc-release-")) / tag
    git("worktree", "add", "--detach", str(place), tag)
    try:
        yield place / "src"
    finally:
        git("worktree", "remove", "--force", str(place), check=False)
        shutil.rmtree(place.parent, ignore_errors=True)


def answered_otherwise(tag: str) -> list[str]:
    """What differs between the last release's answers to the kept flights and this engine's."""
    with release(tag) as source:
        before = replayed(source)
    return list(difflib.unified_diff(before, replayed(ROOT / "src"), tag, "now", lineterm="", n=3))


def data_mark() -> str:
    """X-Plane's navigation data, by the size and time of its files: another cycle is another set of flights."""
    from proatc.config import load_config
    from proatc.navdata import AirportDB

    root = AirportDB.open(load_config().sim.xplane_path).xplane_root
    places = [*root.glob("Custom Data/*.dat"), *root.glob("Resources/default data/*.dat")]
    places += root.glob("Global Scenery/Global Airports/Earth nav data/apt.dat")
    marks = sorted(f"{path.name} {path.stat().st_size} {int(path.stat().st_mtime)}" for path in places)
    return hashlib.sha256("\n".join(marks).encode()).hexdigest()[:16]


def complete(folder: Path, only: str | None, mark: str) -> bool:
    """Whether the sweeps asked for are all there, of the same data."""
    from proatc.battery import chosen

    kept = folder / "data.txt"
    if not kept.exists() or kept.read_text(encoding="utf-8").strip() != mark:
        return False
    return all((folder / f"{sweep.name}.jsonl").exists() for sweep in chosen(only))


def fly(source: Path, out: Path, only: str | None, workers: int, mark: str, against: Path | None = None) -> int:
    (out / "data.txt").unlink(missing_ok=True)  # until it is whole
    more = [*(["--only", only] if only else []), *(["--against", str(against)] if against else [])]
    code = proatc("verify-battery", "--out", str(out), "--workers", str(workers), *more, source=source)
    if (out / "battery.json").exists():
        (out / "data.txt").write_text(mark + "\n", encoding="utf-8")
    return code


def fly_release(tag: str, out: Path, only: str | None, workers: int, mark: str) -> None:
    """The last release's own flights, flown by the engine of its tag."""
    with release(tag) as source:
        out.mkdir(parents=True, exist_ok=True)
        fly(source, out, only, workers, mark)
    if not complete(out, only, mark):
        raise SystemExit(f"The flights of {tag} were not all flown.")


def sim_runs() -> bool:
    if sys.platform == "win32":
        told = subprocess.run(["tasklist", "/FI", "IMAGENAME eq X-Plane.exe"], capture_output=True, text=True, check=False)
        return "X-Plane.exe" in told.stdout
    return subprocess.run(["pgrep", "-x", "X-Plane|X-Plane-x86_64"], capture_output=True, check=False).returncode == 0


def worse(folder: Path) -> int:
    rows = json.loads((folder / "battery.json").read_text(encoding="utf-8"))
    if any("both" not in row or row["both"] < row["flights"] * 0.95 for row in rows):
        raise SystemExit("The flights are not those of the last release: nothing was compared.")
    return sum(row["worse"] for row in rows)


def mark_commit(words: str) -> None:
    commit = git("rev-parse", "HEAD")
    subprocess.run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/statuses/{commit}", "--silent", "-f", "state=success",
         "-f", f"context={CONTEXT}", "-f", f"description={words[:140]}"],
        cwd=ROOT, check=True,
    )  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description="Check this commit's engine over real airports, and mark it on GitHub.")
    parser.add_argument("--all", action="store_true", help="every sweep of the battery")
    parser.add_argument(
        "--accept", metavar="REASON", default="", help="why flights that are worse, or answered otherwise, are right"
    )
    parser.add_argument("--without-kept", action="store_true", help="on a computer with no kept flights")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) * 3 // 4))
    parser.add_argument("--no-mark", action="store_true", help="only check: nothing is sent to GitHub")
    args = parser.parse_args()

    if git("status", "--porcelain", "--", ENGINE):
        raise SystemExit("The engine has changes that are not committed: what is checked would not be what is released.")
    if sim_runs():
        raise SystemExit("X-Plane is running. Its pilot comes first: try again when it is closed.")
    os.environ["PROATC_HOME"] = str(home())
    tag, only, mark = last_release(), None if args.all else SWEEPS, data_mark()
    flown, kept = home() / "logs" / "sweeps", list((home() / "logs" / "regression").glob("*.accepted.json"))
    before, now = flown / tag, flown / git("rev-parse", "--short=12", "HEAD")

    print(f"1 of 3: the kept flights, beside the answers of {tag}", flush=True)
    wrong, differs = [], answered_otherwise(tag) if kept else []
    print("\n".join(differs) if differs else "no answer is another", flush=True)
    if differs and not args.accept:
        wrong.append(f"a kept flight is answered otherwise than by {tag}: read the lines above")
    if not kept and not args.without_kept:
        wrong.append(f"there are no kept flights in {home()} to check (--without-kept)")
    print("2 of 3: real airports", flush=True)
    wrong += [] if proatc("verify-data", source=ROOT / "src") == 0 else ["something is wrong at a real airport"]
    print(f"3 of 3: real flights, beside those of {tag}", flush=True)
    if not complete(before, only, mark):
        fly_release(tag, before, only, args.workers, mark)
    now.mkdir(parents=True, exist_ok=True)
    fly(ROOT / "src", now, only, args.workers, mark, against=before)
    count = worse(now)
    if count and not args.accept:
        wrong.append(f"{count} flights are worse than in {tag}: read {now}/*.against.txt")
    if wrong:
        print("NOT verified: " + "; ".join(wrong))
        return 1
    words = f"No flight is worse than in {tag}" if not count else f"{count} flights differ from {tag}"
    words += "; kept flights are answered otherwise" if differs else ""
    words += f", accepted: {args.accept}" if count or differs else ""
    words += "" if kept else "; no kept flights there"
    print(f"Verified. {words}.")
    if not args.no_mark:
        mark_commit(words)
    return 0


if __name__ == "__main__":
    sys.exit(main())
