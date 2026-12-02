"""Compute the next semantic version from Conventional Commits (owner: Lucía, ADR-009).

Used by .github/workflows/release.yaml on every push to main:

  last tag vX.Y.Z  +  commits since that tag  ->  next version
    "feat!: ..." or "BREAKING CHANGE:" in the body  -> major (X+1.0.0)
    "feat: ..."                                       -> minor (X.Y+1.0)
    "fix: ..." / "perf: ..."                          -> patch (X.Y.Z+1)
    anything else (docs, ci, chore, test, ...)        -> no release

No tag yet = start from 0.0.0. The script only computes the version; the
workflow creates the git tag and the GitHub Release. Nothing is committed to
main, so it works with branch protection.

Writes `released`, `version` and `tag` to $GITHUB_OUTPUT when it is set.
"""

import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable

HEADER = re.compile(r"^(?P<type>\w+)(\([^)]*\))?(?P<breaking>!)?: ")
BUMPS = {"major": 3, "minor": 2, "patch": 1}


def parse_version(tag: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag.strip())
    if not m:
        raise ValueError(f"not a semantic version tag: {tag!r}")
    return int(m[1]), int(m[2]), int(m[3])


def bump_kind(messages: Iterable[str]) -> str | None:
    """Highest bump required by any commit message (full message: subject + body)."""
    best = None
    for msg in messages:
        m = HEADER.match(msg.strip())
        kind = None
        if (m and m["breaking"]) or "BREAKING CHANGE:" in msg or "BREAKING-CHANGE:" in msg:
            kind = "major"
        elif m and m["type"] == "feat":
            kind = "minor"
        elif m and m["type"] in ("fix", "perf"):
            kind = "patch"
        if kind and (best is None or BUMPS[kind] > BUMPS[best]):
            best = kind
    return best


def next_version(current: tuple[int, int, int], kind: str | None) -> tuple[int, int, int] | None:
    major, minor, patch = current
    if kind == "major":
        return major + 1, 0, 0
    if kind == "minor":
        return major, minor + 1, 0
    if kind == "patch":
        return major, minor, patch + 1
    return None


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def compute(git: Callable[..., str] = _git) -> tuple[str | None, str | None]:
    """Returns (last_tag, next_version) using the repository history."""
    try:
        last_tag = git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*").strip()
    except subprocess.CalledProcessError:
        last_tag = None  # first release
    rev_range = f"{last_tag}..HEAD" if last_tag else "HEAD"
    raw = git("log", "--format=%B%x00", rev_range)
    messages = [m for m in raw.split("\x00") if m.strip()]
    current = parse_version(last_tag) if last_tag else (0, 0, 0)
    nxt = next_version(current, bump_kind(messages))
    return last_tag, ".".join(map(str, nxt)) if nxt else None


def write_outputs(version: str | None) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"released={'true' if version else 'false'}\n")
        f.write(f"version={version or ''}\n")
        f.write(f"tag={'v' + version if version else ''}\n")


def main(git: Callable[..., str] = _git) -> int:
    last_tag, version = compute(git)
    if version:
        print(f"{last_tag or 'no tag'} -> v{version}")
    else:
        print(f"{last_tag or 'no tag'}: no fix/feat/breaking commits, no release")
    write_outputs(version)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
