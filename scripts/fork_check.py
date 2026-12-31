"""What this fork changed in OpenAlgo's own files, and what the next update would meet.

    uv run python scripts/fork_check.py             # changed files, and a merge tried out
    uv run python scripts/fork_check.py --no-fetch  # without asking GitHub first

Every official file the fork edits has a row in docs/fork/README.md saying why.
An edited file with no row, or a row whose files are no longer edited, fails the
check. So does a file of ours that asks the broker for prices and has no row in
docs/fork/DATA.md, which says what is held already. The merge is only tried out in git's own store: no file, branch or
index changes. Exit 1 when the list is wrong; a merge conflict is only reported.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "docs" / "fork" / "README.md"
DATA = ROOT / "docs" / "fork" / "DATA.md"
UPSTREAM = "upstream/main"
# The calls that spend the broker's request allowance on prices.
ASKS = {
    "day_candles",
    "get_depth",
    "get_history",
    "get_history_with_auth",
    "get_multiquotes",
    "get_multiquotes_with_auth",
    "get_option_chain",
    "get_quotes",
    "get_quotes_with_auth",
    "latest_minutes",
    "latest_readings",
    "one_day",
}
# Not features: the broker's own code, tests, tools and what a trader writes.
NOT_FEATURES = ("broker/", "test/", "scripts/", "strategies/", "upgrade/")
# Built by CI on every push, so both sides always differ there.
BUILT = "frontend/dist/"
_ROW = re.compile(r"^\| `([^`]+)` \|", re.MULTILINE)


def git(*args: str, ok: Sequence[int] = (0,)) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    if done.returncode not in ok:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def listed(text: str) -> list[str]:
    """The files and patterns the fork's list explains."""
    return _ROW.findall(text)


def compare(edited: Iterable[str], rows: Sequence[str]) -> tuple[list[str], list[str]]:
    """(edited files with no row, rows that match no edited file)."""
    files = list(edited)
    unexplained = [f for f in files if not any(fnmatchcase(f, r) for r in rows)]
    unused = [r for r in rows if not any(fnmatchcase(f, r) for f in files)]
    return unexplained, unused


def asks_broker(source: str) -> bool:
    """Whether Python code calls one of ASKS, by name or as an attribute."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            called = node.func
            name = called.id if isinstance(called, ast.Name) else getattr(called, "attr", "")
            if name in ASKS:
                return True
    return False


def names(output: str) -> list[str]:
    return [line for line in output.splitlines() if line and not line.startswith(BUILT)]


def conflicts(output: str) -> list[str]:
    """The files `git merge-tree --name-only` could not merge: the block after the tree id."""
    return names(output.split("\n\n", 1)[0].partition("\n")[2])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--no-fetch", action="store_true", help="use what was fetched last")
    options = parser.parse_args(argv)
    if not options.no_fetch:
        git("fetch", "-q", UPSTREAM.split("/")[0])
    base = git("merge-base", "HEAD", UPSTREAM).strip()
    edited = names(git("diff", "--name-only", "--diff-filter=MD", base))
    added = names(git("diff", "--name-only", "--diff-filter=A", base))
    unexplained, unused = compare(edited, listed(LIST.read_text(encoding="utf-8")))
    print(f"Files of our own: {len(added)}. Official files we edited: {len(edited)}.")
    for name in unexplained:
        print(f"  NOT EXPLAINED in docs/fork/README.md: {name}")
    for row in unused:
        print(f"  NO LONGER EDITED, remove its row: {row}")

    ours = [f for f in added if f.endswith(".py") and not f.startswith(NOT_FEATURES)]
    asking = [f for f in ours if asks_broker((ROOT / f).read_text(encoding="utf-8"))]
    unshared, silent = compare(asking, listed(DATA.read_text(encoding="utf-8")))
    print(f"Files of our own that ask the broker for prices: {len(asking)}.")
    for name in unshared:
        print(f"  ASKS THE BROKER, use what docs/fork/DATA.md lists or add a row: {name}")
    for row in silent:
        print(f"  NO LONGER ASKS, remove its row from docs/fork/DATA.md: {row}")

    waiting = git("rev-list", "--count", f"HEAD..{UPSTREAM}").strip()
    print(f"Official changes waiting: {waiting}.")
    if waiting != "0":
        theirs = set(names(git("diff", "--name-only", base, UPSTREAM)))
        both = sorted(theirs & set(edited))
        tried = git("merge-tree", "--write-tree", "--name-only", "HEAD", UPSTREAM, ok=(0, 1))
        stuck = conflicts(tried)
        print(f"  Files both sides edited: {len(both)}. To settle by hand: {len(stuck)}.")
        for name in both:
            print(f"  {'BY HAND ' if name in stuck else 'by git  '} {name}")
    return 1 if unexplained or unused or unshared or silent else 0


if __name__ == "__main__":
    sys.exit(main())
