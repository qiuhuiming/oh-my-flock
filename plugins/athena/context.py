"""Read visible conversation text for a Herdr session. No tool payloads or reasoning."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "argus"))
import herdr
from sources import CLAUDE_HOME, CODEX_HOME

ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")


def native(p: dict) -> str:
    tool = p["agent"].removesuffix("-bg")
    ref = p.get("agent_session") or {}
    bg = (p.get("tokens") or {}).get("bg_sid")
    sid = ref.get("value") if ref.get("agent", tool) == tool and ref.get("kind", "id") == "id" else None
    if bg and sid and bg != sid:
        return ""
    value = sid or bg or ""
    return value if isinstance(value, str) and ID.fullmatch(value) else ""


def logfile(tool: str, sid: str) -> Path | None:
    if not sid or tool not in ("codex", "claude"):
        return None
    if tool == "codex":
        root = CODEX_HOME / "sessions"
        pattern = f"*/*/*/rollout-*-{sid}.jsonl"
    else:
        root = CLAUDE_HOME / "projects"
        pattern = f"*/{sid}.jsonl"
    paths = [p for p in root.glob(pattern) if p.is_file() and p.resolve().is_relative_to(root.resolve())]
    return paths[0] if len(paths) == 1 else None


def message(tool: str, record: dict) -> dict | None:
    if tool == "codex":
        # event_msg contains duplicates of response_item messages.
        if record.get("type") != "response_item":
            return None
        msg = record["payload"]
        if msg.get("type") != "message":
            return None
    else:
        if record.get("isSidechain") or record.get("isMeta") or record.get("type") not in ("user", "assistant"):
            return None
        msg = record["message"]
    role = msg.get("role")
    if role not in ("user", "assistant"):
        return None
    text = msg.get("content", "")
    if isinstance(text, list):
        text = "\n".join(b["text"] for b in text if b.get("type") in ("text", "input_text", "output_text"))
    if not isinstance(text, str) or not text.strip():
        return None
    if role == "user" and text.lstrip().startswith(("<environment_context>", "# AGENTS.md instructions for ",
                                                   "<system-reminder>", "<permissions instructions>")):
        return None
    return {"role": role, "text": text, "time": record.get("timestamp")}


def is_secretary(path, tool, intro):
    # Ignore mentions in tool output, skill instructions and ordinary conversation.
    with path.open("rb") as f:
        for raw in f.read(512 * 1024).splitlines():
            if intro.encode() not in raw:
                continue
            try:
                item = message(tool, json.loads(raw))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            if item and item["role"] == "user" and item["text"].startswith(intro):
                return True
    return False


def transcript(path: Path, tool: str, offset: int = 0) -> tuple[list, int]:
    out = []
    with path.open("rb") as f:
        f.seek(offset)
        for raw in f:
            if not raw.endswith(b"\n"):
                break
            offset += len(raw)
            if tool == "codex" and b'"response_item"' not in raw:
                continue
            try:
                item = message(tool, json.loads(raw))
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            if item:
                out.append(item)
    return out, offset


def last_turns(messages: list, count: int) -> list:
    for i in range(len(messages) - 1, -1, -1):
        if messages[i]["role"] == "user":
            count -= 1
            if not count:
                return messages[i:]
    return messages


def visible(pane: str) -> str:
    result = herdr.rpc("agent.read", target=pane, source="visible")
    return result["read"]["text"]
