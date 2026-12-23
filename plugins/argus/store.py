"""What the plugin remembers: aliases, pins, hidden sessions, unsent replies and view options."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path

STATE = Path(os.environ.get("HERDR_PLUGIN_STATE_DIR")
             or Path.home() / ".local/state/herdr/plugins/local.argus")


def load(name: str) -> dict:
    try:
        data = json.loads((STATE / f"{name}.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(path: Path, text: str) -> None:
    """Replace a file in one step, so readers never see half of it."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, path)


@contextlib.contextmanager
def edit(name: str):
    """Load, change and save under a lock: the watcher and the list both write."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load(name)
        before = json.dumps(data)
        yield data
        if json.dumps(data) != before:
            write(STATE / f"{name}.json", json.dumps(data, ensure_ascii=False, indent=1))


def scope_sessions(pairs: set[tuple[str, str]]) -> None:
    """Move old unqualified keys only when the session has a single known owner."""
    owners = {}
    for old, key in pairs:
        if owners.setdefault(old, key) != key:
            owners[old] = None
    for name in ("aliases", "hidden", "drafts"):
        old_keys = owners.keys() & load(name).keys()
        if not old_keys:
            continue
        with edit(name) as data:
            for old in old_keys:
                key = owners[old]
                if key and key not in data and old in data:
                    data[key] = data.pop(old)


def set_alias(key: str, alias: str) -> None:
    """An empty alias goes back to the session's own name."""
    with edit("aliases") as names:
        if alias:
            names[key] = alias
        else:
            names.pop(key, None)


def set_draft(key: str, text: str) -> None:
    with edit("drafts") as drafts:
        if text:
            drafts[key] = text
        else:
            drafts.pop(key, None)
