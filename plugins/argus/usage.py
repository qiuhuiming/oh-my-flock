"""How long a session has been at its current turn, and the tokens it has used, from its own log.

Claude and Codex add lines to a log while they work. The format isn't a documented interface, so a
session whose log can't be read has no numbers, and neither has any other agent.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from sources import CLAUDE_HOME, session_key, timestamp
from text import count, span

# Only lines with one of these are worth parsing. Logs can be over 100 MB.
MARKS = {"claude": (b'"usage"', b'"turnPromptId"', b'"origin"', b'"turn_duration"'),
         "codex": (b'"token_count"', b'"task_started"', b'"task_complete"', b'"turn_aborted"')}


class Log:
    """Totals of one log. Reading it again only reads what was added."""

    def __init__(self, tool: str, path: Path):
        self.tool, self.path, self.at = tool, path, 0
        self.turn: str | None = None
        self.since: float | None = None  # when the current turn started
        self.spent: dict[str, tuple[int, int]] = {}  # message -> tokens in, tokens out

    def read(self) -> None:
        size = os.stat(self.path).st_size
        if size < self.at:  # replaced
            self.__init__(self.tool, self.path)
        if size == self.at:
            return
        take = self.claude if self.tool == "claude" else self.codex
        with open(self.path, "rb") as f:
            f.seek(self.at)
            for line in f:
                if not line.endswith(b"\n"):
                    break  # still being written
                self.at += len(line)
                if any(m in line for m in MARKS[self.tool]):
                    try:
                        take(json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass

    def claude(self, x: dict) -> None:
        if x.get("isSidechain"):
            return
        if x["type"] == "assistant":  # a message takes several lines, each with the usage so far
            use = x["message"]["usage"]
            self.spent[x["message"]["id"]] = (sum(use.get(k) or 0 for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")), use["output_tokens"])
        elif x["type"] == "user":
            # Compacting adds lines to the same turn. A few turns that Claude starts itself have no ID.
            turn = x.get("turnPromptId") or (x["uuid"] if x.get("origin") and not self.since else None)
            if turn and turn != self.turn:
                self.turn, self.since = turn, timestamp(x["timestamp"])
        elif x.get("subtype") == "turn_duration":
            self.since = None

    def codex(self, x: dict) -> None:
        p = x["payload"]
        if p["type"] == "token_count" and p.get("info"):
            total = p["info"]["total_token_usage"]
            self.spent["all"] = total["input_tokens"], total["output_tokens"]
        elif p["type"] == "task_started":
            self.since = p.get("started_at") or timestamp(x["timestamp"])
        elif p["type"] in ("task_complete", "turn_aborted"):
            self.since = None


LOGS: dict[str, Log] = {}


def find(s: dict) -> Path | None:
    if s["tool"] == "claude":
        logs = [(p.stat().st_mtime, p) for p in (CLAUDE_HOME / "projects").glob(f"*/{s['id']}.jsonl")]
        return max(logs)[1] if logs else None
    return Path(s["log"]) if s.get("log") else None


def line(s: dict | None, working: bool) -> str:
    """"1h24m ↑ 58.5M ↓ 758.7k": the turn so far, if it's working, and the session's tokens. Or ""."""
    if not s or s["tool"] not in MARKS or not s["id"]:
        return ""
    key = session_key(s)
    try:
        log = LOGS.get(key)
        if not log:
            path = find(s)
            if not path:
                return ""
            log = LOGS[key] = Log(s["tool"], path)
        log.read()
    except OSError:  # moved or deleted: look for it again next time
        LOGS.pop(key, None)
        return ""
    sent, received = (sum(n) for n in zip(*log.spent.values())) if log.spent else (0, 0)
    return " ".join(([span(time.time() - log.since)] if working and log.since else [])
                    + ([f"↑ {count(sent)} ↓ {count(received)}"] if sent or received else []))
