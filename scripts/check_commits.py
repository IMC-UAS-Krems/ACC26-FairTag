"""Fail if a PR title (or any message given) doesn't follow Conventional Commits (owner: Lucía, ADR-009).

With "Squash and merge" the PR title becomes the commit on main, and the
version number is computed from it (scripts/next_version.py), so a badly
formatted title would silently skip a release. Commits inside a PR are not
checked and can be named freely.

Usage (CI, .github/workflows/pr-title.yaml):  python scripts/check_commits.py "<PR title>"
"""

import re
import sys

TYPES = ("feat", "fix", "perf", "docs", "style", "refactor", "test", "build", "ci", "chore", "revert")
PATTERN = re.compile(rf"^({'|'.join(TYPES)})(\([\w\-./ ]+\))?!?: \S.*")


def is_valid(subject: str) -> bool:
    subject = subject.strip()
    if subject.startswith(("Merge ", "Revert ")):  # created by git/GitHub itself
        return True
    return bool(PATTERN.match(subject))


def main(subjects: list[str]) -> int:
    subjects = [s for s in subjects if s.strip()]
    bad = [s for s in subjects if not is_valid(s)]
    for s in bad:
        print(f"::error::Not a Conventional Commit: {s!r}")
    if bad:
        print(f"Use '<type>(optional scope): description' with type in {', '.join(TYPES)}.")
        print("Examples: 'feat(api): add audit endpoint', 'fix: handle empty catalogue', 'feat!: new score format'")
        return 1
    print(f"{len(subjects)} message(s) OK")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
