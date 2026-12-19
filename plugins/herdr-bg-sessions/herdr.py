"""herdr's socket API. Reading is cheap and unlogged; herdr logs most writes, so write only changes."""
from __future__ import annotations

import json
import os
import socket
from pathlib import Path

PLUGIN = os.environ.get("HERDR_PLUGIN_ID", "local.bg-sessions")
SOURCE = f"plugin:{PLUGIN}"
SOCKET = os.environ.get("HERDR_SOCKET_PATH") or str(
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "herdr/herdr.sock")

# The herdr server may have been started without the user's shell PATH.
os.environ["PATH"] = os.pathsep.join(
    [os.environ.get("PATH", ""), str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"])


class HerdrError(RuntimeError):
    def __init__(self, error: dict):
        super().__init__(error.get("message") or error.get("code") or "herdr refused the request")
        self.code = error.get("code")


def rpc(method: str, **params) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(5)
        s.connect(SOCKET)
        s.sendall(json.dumps({"id": "bg", "method": method, "params": params}).encode() + b"\n")
        line = s.makefile().readline()
    if not line:
        raise HerdrError({"message": "herdr closed the connection"})
    reply = json.loads(line)
    if "error" in reply:
        raise HerdrError(reply["error"])
    return reply["result"]


def snapshot() -> dict:
    """Workspaces, tabs, panes and focus in one call."""
    return rpc("session.snapshot")["snapshot"]


def server_id() -> int:
    """Changes when herdr restarts, which can be too quick to notice in any other way."""
    return os.stat(SOCKET).st_ino


def set_tokens(pane: str, tokens: dict[str, str | None], source: str = SOURCE, **extra) -> None:
    """Sidebar text for a pane. None clears a token."""
    rpc("pane.report_metadata", pane_id=pane, source=source, tokens=tokens, **extra)
