"""What git says about a folder."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import herdr  # noqa: F401  extends PATH
from text import short_dir


def git(folder: str, *args: str) -> str:
    # Without optional locks, or looking here could make an agent's own git command fail.
    r = subprocess.run(["git", "--no-optional-locks", *args], cwd=folder, capture_output=True, text=True,
                       timeout=20, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r.stdout


def describe(folder: str) -> str:
    """"fix-login · 2 ahead · 3 changed, 1 untracked · worktree of ~/code/app", or "" without git."""
    here = Path(folder)
    if not here.is_dir():
        return "this folder no longer exists"
    root = next((p for p in (here, *here.parents) if (p / ".git").exists() or (p / ".jj").exists()), None)
    if not root:
        return ""
    if not (root / ".git").exists():
        return "jj workspace without git"  # git would describe a repository further up
    own, common = git(folder, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").splitlines()
    parts = status(git(folder, "status", "--porcelain=v2", "--branch"))
    if own != common:
        main = os.path.dirname(common) if os.path.basename(common) == ".git" else common
        parts.append(f"worktree of {short_dir(main, 60)}")
    return " · ".join(parts)


def status(porcelain: str) -> list[str]:
    """`git status --porcelain=v2 --branch` in words."""
    head, commit, ahead, behind = "", "", 0, 0
    files = {"conflicted": 0, "staged": 0, "changed": 0, "untracked": 0}
    for line in porcelain.splitlines():
        kind, _, rest = line.partition(" ")
        if rest.startswith("branch.head "):
            head = rest.split(" ", 1)[1]
        elif rest.startswith("branch.oid "):
            commit = rest.split(" ", 1)[1][:8]
        elif rest.startswith("branch.ab "):
            ahead, behind = (abs(int(n)) for n in rest.split()[1:3])
        elif kind in ("1", "2"):  # then XY: the index, and the files
            files["staged"] += rest[0] != "."
            files["changed"] += rest[1] != "."
        elif kind == "u":
            files["conflicted"] += 1
        elif kind == "?":
            files["untracked"] += 1
    return [f"no branch, at {commit}" if head == "(detached)" else head,
            *([f"{ahead} ahead"] if ahead else []), *([f"{behind} behind"] if behind else []),
            ", ".join(f"{n} {what}" for what, n in files.items() if n) or "clean"]
