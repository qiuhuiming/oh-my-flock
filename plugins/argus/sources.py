"""Identify Herdr clients and manage Claude Code and Codex background sessions.

Listing is read-only and never starts Codex's daemon. `reply` and `remove` change a session.
"""
from __future__ import annotations

import base64
import datetime
import fcntl
import json
import os
import pty
import re
import select
import signal
import socket
import struct
import subprocess
import termios
import time
from functools import lru_cache
from pathlib import Path

import herdr  # also extends PATH
from text import clean, clip, plain

CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
CODEX_HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
CODEX_SOCK = CODEX_HOME / "app-server-control/app-server-control.sock"
DAY = 24 * 3600
INACTIVE_AFTER = 8 * 3600
OPEN_IT = "Press enter to open it and answer there."


class NotSent(RuntimeError):
    """The reply wasn't delivered. The message says why."""


# ------------------------------------------------------------------ pane identity

def session_key(s: dict) -> str:
    """Only Argus keys include the tool. Native commands and bg_sid use the original ID."""
    return f"{s['tool']}:{s['id']}"


def tool_of(p: dict) -> str:
    return (p.get("agent") or (p.get("tokens") or {}).get("bg_tool") or "").removesuffix("-bg")


class Harness:
    """Resolve a Herdr pane to a native conversation, even between session polls."""

    keep_closed = False
    open_command = None
    open_field = "id"
    picker_command = None

    def moved(self, s: dict, sessions: list[dict]) -> bool:
        return False

    def title(self, p: dict) -> str:
        return p.get("terminal_title_stripped") or ""

    def is_client(self, tool: str, name: str, argv: list[str]) -> bool:
        return name == tool or bool(argv and os.path.basename(argv[0]) == tool)

    def path_id(self, path: Path) -> str | None:
        return None

    def native(self, p: dict) -> str | None:
        ref = p.get("agent_session") or {}
        value = ref.get("value")
        if ref.get("agent_id") or ref.get("agent", tool_of(p)) != tool_of(p):
            return None
        if not isinstance(value, str) or not value:
            return None
        if ref.get("kind", "id") == "id":
            return value
        if ref.get("kind") == "path" and os.path.isabs(value):
            return self.path_id(Path(value))
        return None

    def resolve(self, p: dict, process: dict, hits: list[dict]) -> str | None:
        tokens = p.get("tokens") or {}
        if tokens.get("bg_sid") and not tokens.get("bg_live"):
            return tokens["bg_sid"]  # a detached client can leave a stale title and hook
        sid = self.native(p) or process.get("id") or tokens.get("bg_sid")
        if sid:
            return sid
        folder = p.get("foreground_cwd") or p.get("cwd")
        local = [s for s in hits if s["cwd"] == folder]
        return local[0]["id"] if len(local) == 1 else None


class Claude(Harness):
    open_command = "attach"
    open_field = "short"
    picker_command = "agents"

    def moved(self, s: dict, sessions: list[dict]) -> bool:
        # Moving to the background can leave an idle copy under the original name.
        return any(f["tool"] == s["tool"] and f["parent"] == s["id"]
                   and f["started"] > s["updated"] - 60 for f in sessions)

    def path_id(self, path: Path) -> str | None:
        if path.suffix == ".jsonl" and "subagents" not in path.parts:
            return path.stem
        return None

    def resolve(self, p: dict, process: dict, hits: list[dict]) -> str | None:
        # The agents picker can switch without a SessionStart. An attached client may
        # also have moved away from its placeholder's original session.
        tokens = p.get("tokens") or {}
        movable = tokens.get("bg_live") and self.native(p) in (None, tokens.get("bg_sid"))
        if (process.get("picker") or movable) and len(hits) == 1:
            return hits[0]["id"]
        return super().resolve(p, process, hits)


class Codex(Harness):
    # A foreground thread reappears as a recent background thread when its lock is released.
    keep_closed = True
    open_command = "resume"

    def title(self, p: dict) -> str:
        title = super().title(p)
        # Codex blinks this prefix while waiting for an answer. Herdr may strip the marker.
        raw = p.get("terminal_title") or title
        if raw.startswith(("[ ! ] Action Required | ", "[ . ] Action Required | ")):
            title = raw.split(" | ", 1)[1]
        return title.rsplit(" | ", 1)[0]  # "<name> | <folder>"

    def path_id(self, path: Path) -> str | None:
        match = re.fullmatch(r"rollout-.+-([0-9a-fA-F-]{36})[.]jsonl", path.name)
        if match:
            return match[1]
        return None


class Pi(Harness):
    def is_client(self, tool: str, name: str, argv: list[str]) -> bool:
        if len(argv) > 1 and os.path.basename(argv[0]) == "node":
            return os.path.basename(argv[1]) == "pi" or argv[1].endswith("/pi-coding-agent/dist/bundle/cli.js")
        return super().is_client(tool, name, argv)

    def path_id(self, path: Path) -> str | None:
        # The extension usually reports a file. Only the header identifies the session;
        # every message and compaction also has an id of its own.
        try:
            if path.suffix == ".jsonl" and path.is_file():
                return self.header_id(path, path.stat().st_ino)
        except (OSError, ValueError):
            pass  # a new file may not have its header yet
        return f"path:{path}"

    @staticmethod
    @lru_cache(maxsize=128)
    def header_id(path: Path, inode: int) -> str:
        with path.open("rb") as f:
            header = json.loads(f.readline(16384))
        if isinstance(header, dict) and header.get("type") == "session":
            sid = header.get("id")
            if isinstance(sid, str) and sid:
                return sid
        raise ValueError("missing Pi session header")


HARNESSES = {"claude": Claude(), "codex": Codex(), "pi": Pi()}
DEFAULT = Harness()
SHELLS = {"sh", "bash", "zsh", "fish", "dash", "nu", "login"}


def harness_for(tool: str) -> Harness:
    return HARNESSES.get(tool, DEFAULT)


def pane_title(p: dict) -> str:
    return harness_for(tool_of(p)).title(p)


def stored_keys(panes: list[dict], sessions: list[dict]) -> set[tuple[str, str]]:
    """Old state was keyed by native ID, session path or terminal ID."""
    pairs = {(s["id"], session_key(s)) for s in sessions}
    for p in panes:
        tool = tool_of(p)
        if not tool or (p.get("tokens") or {}).get("bg_sid"):
            continue
        sid = harness_for(tool).native(p)
        if sid:
            pairs.add((p["agent_session"]["value"], f"{tool}:{sid}"))
        elif not p.get("agent_session"):
            pairs.add((p["terminal_id"], terminal_key(p)))
    return pairs


def terminal_key(p: dict) -> str:
    return f"{tool_of(p)}:terminal:{p['terminal_id']}"


def pane_sessions(panes: list[dict], sessions: list[dict], running: dict[str, dict]) -> dict[str, str]:
    """Pane -> Argus key. A native reference can outlive a gap in the session list."""
    named: dict[tuple, list[dict]] = {}
    for s in sessions:
        named.setdefault((s["tool"], clean(s["name"]).strip()), []).append(s)
    out = {}
    for p in panes:
        tool, pane = tool_of(p), p["pane_id"]
        if not tool:
            continue
        process = running.get(pane, {})
        if (not isinstance(process, dict) or process.get("terminal") != p["terminal_id"]
                or process.get("tool") != tool):
            process = {}
        if process.get("shell"):
            out[pane] = ""  # Herdr may still list a client after it has quit
            continue
        harness = harness_for(tool)
        hits = named.get((tool, harness.title(p)), [])
        sid = harness.resolve(p, process, hits)
        if sid:
            out[pane] = f"{tool}:{sid}"
    return out


def process_ref(p: dict, processes: list[dict], sessions: list[dict], previous: dict | None) -> dict:
    """Keep an observed ID only while the same client owns this terminal."""
    tool = tool_of(p)
    harness = harness_for(tool)
    result = {"terminal": p["terminal_id"], "tool": tool}
    if processes and all((x.get("name") or "").lstrip("-") in SHELLS for x in processes):
        return result | {"shell": True}
    for proc in processes:
        pid, argv = proc.get("pid"), proc.get("argv") or []
        if not pid or not harness.is_client(tool, proc.get("name") or "", argv):
            continue
        result["pid"] = pid
        if harness.picker_command and argv[1:2] == [harness.picker_command]:
            return result | {"picker": True}
        sid = harness.native(p)
        if not sid and previous and all(previous.get(k) == v for k, v in result.items()):
            sid = previous.get("id")
        if not sid:
            arg = argv[2] if len(argv) > 2 and argv[1] == harness.open_command else None
            hits = {s["id"] for s in sessions if s["tool"] == tool and (
                s["pid"] == pid or (arg and arg in (s["id"], s[harness.open_field])))}
            if len(hits) == 1:
                sid = hits.pop()
        if sid:
            result["id"] = sid
        break
    return result


# ------------------------------------------------------------------ Claude

def claude_agents(include_completed: bool = False) -> list[dict]:
    cmd = ["claude", "agents", "--json"] + (["--all"] if include_completed else [])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:200] or f"claude agents exited {r.returncode}")
    return json.loads(r.stdout)


def claude_job(short: str) -> dict:
    """Claude's own summary of a background session: its question, its result, when it last changed.

    The file isn't a documented interface, so nothing may depend on it being there.
    """
    try:
        job = json.loads((CLAUDE_HOME / "jobs" / short / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return job if isinstance(job, dict) else {}


def timestamp(iso: str | None) -> float | None:
    if not isinstance(iso, str):
        return None
    try:
        return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_claude(x: dict, job: dict | None = None) -> dict:
    job = job or {}
    bg = x.get("kind") == "background"
    raw = (x.get("state") if bg else None) or x.get("status") or "idle"
    state = {"busy": "working", "waiting": "blocked"}.get(raw, raw)
    menu = None
    if x.get("status") == "waiting":  # a prompt is on screen, so typed text could pick an option
        state, menu = "blocked", x.get("waitingFor") or "a prompt"
    note = job.get("detail") or ""
    if state == "blocked":  # for a menu, the detail is only what it was doing before
        asks = job.get("needs") or ("" if menu else note)
        note = asks.removeprefix("answer: ") or f"Waiting for you: {menu or 'an answer'}"
    elif state != "working":
        note = (job.get("output") or {}).get("result") or note
    sid = x.get("sessionId") or x.get("id") or ""
    started = (x.get("startedAt") or 0) / 1000
    updated = timestamp(job.get("updatedAt")) or started
    ended = timestamp(job.get("lastTerminalAt"))
    idle_since = None
    if ended and state in ("idle", "done") and x.get("status") != "busy":
        idle_since = max(ended, updated)
    return {"tool": "claude", "id": sid, "short": x.get("id") or sid[:8], "background": bg,
            "name": x.get("name") or sid[:8], "cwd": x.get("cwd") or "", "state": state, "menu": menu,
            "note": clean(plain(note)).strip(), "updated": updated, "idle_since": idle_since,
            "ended": job.get("lastTerminalAt") or "", "started": started, "pid": x.get("pid"),
            "busy": x.get("status") == "busy", "parent": job.get("forkParentSessionId")}


def claude_sessions(include_completed: bool = False) -> list[dict]:
    return [parse_claude(x, claude_job(x["id"]) if x.get("id") else None)
            for x in claude_agents(include_completed)]


# ------------------------------------------------------------------ Codex

class CodexClient:
    """Minimal WebSocket JSON-RPC client for the Codex app-server control socket."""

    def __init__(self, path: Path | None = None):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(5)
        try:
            self.s.connect(os.path.realpath(path or CODEX_SOCK))  # the link target fits sun_path
            self.f = self.s.makefile("rb")
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall((f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                            f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
            if b" 101 " not in self.f.readline():
                raise RuntimeError("codex app-server refused the connection")
            while self.f.readline().strip():
                pass
            self.n = 0
            # The first client's name becomes the originator of every later session in this
            # daemon. This name, which Codex's own health checks use, is exempt from that.
            self.call("initialize", {"clientInfo": {"name": "codex_app_server_daemon", "version": "0"}})
            self._send(1, json.dumps({"method": "initialized"}).encode())
        except BaseException:
            self.s.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.f.close()
        self.s.close()

    def _send(self, op: int, data: bytes) -> None:
        n, mask = len(data), os.urandom(4)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += b"\xfe" + n.to_bytes(2, "big")
        else:
            head += b"\xff" + n.to_bytes(8, "big")
        self.s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data)))

    def _read(self, n: int) -> bytes:
        data = self.f.read(n)
        if len(data) != n:
            raise RuntimeError("codex app-server closed the connection")
        return data

    def receive(self) -> dict:
        buf = b""
        while True:
            a, b = self._read(2)
            n = b & 127
            if n > 125:
                n = int.from_bytes(self._read(2 if n == 126 else 8), "big")
            data, op = self._read(n), a & 15
            if op == 9:
                self._send(10, data)
            elif op == 8:
                raise RuntimeError("codex app-server closed the connection")
            elif op in (0, 1):
                buf += data
                if a & 0x80:
                    return json.loads(buf)

    def call(self, method: str, params: dict) -> dict:
        self.n += 1
        self._send(1, json.dumps({"id": self.n, "method": method, "params": params}).encode())
        while True:
            msg = self.receive()
            if msg.get("id") == self.n and "method" not in msg:
                if "error" in msg:
                    raise RuntimeError(f"codex {method}: {msg['error'].get('message')}")
                return msg["result"]

    def last_turn(self, thread: str, view: str = "summary") -> dict:
        turns = self.call("thread/turns/list", {"threadId": thread, "limit": 1, "itemsView": view})["data"]
        return turns[0] if turns else {}


def codex_lock_holders() -> dict[str, set[int]]:
    """Thread ID -> PIDs that have it open. Codex locks a thread's file while it runs it."""
    locks = [str(p) for p in (CODEX_HOME / "thread-writer-locks").glob("[0-9a-f]*.lock")]
    if not locks:
        return {}
    # lsof exits 1 when some files aren't open, which is normal here.
    r = subprocess.run(["lsof", "-F", "pn", "--", *locks], capture_output=True, text=True, timeout=10,
                       stdin=subprocess.DEVNULL)
    held, pid = {}, 0
    for line in r.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and line.endswith(".lock"):
            held.setdefault(Path(line[1:]).stem, set()).add(pid)
    return held


def codex_question(client: CodexClient, thread: str, flags: list[str]) -> str:
    """What Codex said before it stopped for you. Only the client that runs it sees the command."""
    what = "Needs your approval" if "waitingOnApproval" in flags else "Asks you a question"
    said = [i["text"] for i in client.last_turn(thread, "full").get("items", [])
            if i["type"] == "agentMessage" and i.get("text")]
    return f"{what}: {plain(said[-1])}" if said else what


@lru_cache(maxsize=128)
def codex_turn_end(path: str, size: int, mtime_ns: int) -> float | None:
    """An unloaded thread may have stopped mid-turn. Check the tail once per log revision."""
    with open(path, "rb") as f:
        f.seek(max(0, size - 65536))
        lines = f.read(65536).splitlines()
    for line in reversed(lines):
        event = json.loads(line)
        if event.get("type") != "event_msg":
            continue
        kind = event["payload"]["type"]
        if kind in ("task_complete", "turn_aborted"):
            return timestamp(event.get("timestamp"))
        if kind in ("task_started", "user_message", "agent_message"):
            break
    return None


def parse_codex(t: dict, open_elsewhere: bool = False) -> dict | None:
    source = t.get("source")
    if (t.get("parentThreadId") or t.get("ephemeral") or t.get("attachedToThreadId")
            or t.get("threadSource") == "tui_side_chat" or (isinstance(source, dict) and "subAgent" in source)):
        return None  # child threads, side chats and internal helpers have no tab of their own
    st = t.get("status") or {}
    flags = st.get("activeFlags") or []
    if open_elsewhere:
        state = "open"  # the daemon can't tell whether that process is busy
    elif st.get("type") == "active":
        state = "blocked" if flags else "working"
    else:
        state = {"systemError": "failed", "idle": "done", "notLoaded": "idle"}.get(
            st.get("type"), st.get("type") or "idle")
    updated = t.get("updatedAt") or t.get("createdAt") or 0
    idle_since = t.get("updatedAt") if state == "done" else None
    if (not open_elsewhere and st.get("type") == "notLoaded" and t.get("path")
            and t.get("updatedAt") and time.time() - updated > INACTIVE_AFTER):
        try:
            stat = os.stat(t["path"])
            ended = codex_turn_end(t["path"], stat.st_size, stat.st_mtime_ns)
            if ended:
                idle_since = max(ended, updated)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass  # missing or incomplete log: keep it bright
    name = t.get("name") or (t.get("preview") or "").strip().split("\n")[0] or t["id"][-8:]
    return {"tool": "codex", "id": t["id"], "short": t["id"][-8:], "background": not open_elsewhere,
            "name": name, "cwd": t.get("cwd") or "", "state": state,
            "menu": "an approval or an answer" if flags else None, "note": "", "updated": updated,
            "idle_since": idle_since,
            "ended": "" if st.get("type") == "active" else str(updated),
            "started": t.get("createdAt") or 0, "pid": None, "busy": st.get("type") == "active",
            "parent": t.get("forkedFromId"), "log": t.get("path")}


def codex_sessions(include_old: bool = False) -> list[dict]:
    """Loaded threads, threads open in other Codex processes, and recent ones."""
    if not CODEX_SOCK.exists():
        return []
    try:
        client = CodexClient()
    except (ConnectionRefusedError, FileNotFoundError):
        return []
    with client as c:
        loaded, cursor = [], None
        while True:
            page = c.call("thread/loaded/list", {"cursor": cursor} if cursor else {})
            loaded += page["data"]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        threads = {t["id"]: t for t in c.call("thread/list", {"limit": 50, "sortKey": "updated_at"})["data"]}
        held = set(codex_lock_holders()) - set(loaded)
        for tid in [*loaded, *(held - set(threads))]:
            try:
                t = c.call("thread/read", {"threadId": tid})["thread"]
            except RuntimeError:
                threads.pop(tid, None)  # unloaded or removed between the two calls
                continue
            # Before the first message the TUI already has a loaded ID and a proposed
            # rollout path. Only its terminal belongs in the panel until it has content.
            if (tid not in threads and (t.get("status") or {}).get("type") == "idle"
                    and not (t.get("name") or t.get("preview") or t.get("forkedFromId"))
                    and not (t.get("path") and Path(t["path"]).is_file())):
                continue
            threads[tid] = t
        out = []
        for tid, t in threads.items():
            s = parse_codex(t, tid in held)
            if not s or (s["state"] == "idle" and not include_old and time.time() - s["updated"] > DAY):
                continue
            if s["menu"]:
                s["note"] = clean(codex_question(c, tid, t["status"]["activeFlags"]))
            out.append(s)
    return out


# ------------------------------------------------------------------ both

def collect(include_old: bool = False) -> tuple[list[dict], dict[str, str]]:
    """All sessions, plus an error per source that couldn't be read."""
    out, errors = [], {}
    for name, fn in (("claude", claude_sessions), ("codex", codex_sessions)):
        try:
            out += fn(include_old)
        except FileNotFoundError:
            pass  # not installed
        except Exception as e:  # one broken source must not hide the other
            errors[name] = str(e) or type(e).__name__
    return out, errors


def last_message(s: dict) -> str:
    """The session's latest full message, to read before replying."""
    if s["tool"] == "claude":
        try:
            with open(CLAUDE_HOME / "jobs" / s["short"] / "timeline.jsonl", "rb") as f:
                f.seek(max(0, os.fstat(f.fileno()).st_size - 300_000))
                lines = f.read().decode(errors="replace").splitlines()
        except OSError:
            return ""
        for line in reversed(lines):
            try:
                text = json.loads(line).get("text")
            except ValueError:
                continue
            if text:
                return text
        return ""
    with CodexClient() as c:
        texts = [i["text"] for i in c.last_turn(s["id"]).get("items", [])
                 if i["type"] == "agentMessage" and i.get("text")]
    return texts[-1] if texts else ""


def open_argv(s: dict) -> list[str]:
    harness = harness_for(s["tool"])
    if not harness.open_command:
        raise ValueError("No background client for this agent")
    return [s["tool"], harness.open_command, s[harness.open_field]]


# ------------------------------------------------------------------ replying

def reply(s: dict, text: str, pane: str | None = None) -> None:
    """Deliver a reply without opening the session. Raises NotSent if it didn't arrive."""
    text = "".join(c for c in text.replace("\t", "  ") if c == "\n" or c.isprintable()).strip()
    if not text:
        raise NotSent("There's nothing to send.")
    if s["background"] and s["tool"] == "claude":
        claude_reply(s, text)
    elif s["background"] and s["tool"] == "codex":
        codex_reply(s, text)
    elif pane:
        pane_reply(s, text, pane)
    else:
        raise NotSent("It's open in a terminal outside herdr. Answer it there.")


def claude_now(s: dict) -> dict:
    """The session as it is this moment. Refuses while a permission prompt or a menu is on screen."""
    now = next((x for x in claude_agents(True) if x.get("sessionId") == s["id"]), None)
    if not now:
        raise NotSent("That session no longer exists.")
    now = parse_claude(now)
    if now["menu"]:
        raise NotSent(f"It's showing a menu or a permission prompt ({now['menu']}). {OPEN_IT}")
    return now


def drain(fd: int, quiet: float, limit: float) -> bytes:
    """Read until nothing has arrived for `quiet` seconds, the terminal closed, or `limit` passed."""
    out, end = b"", time.time() + limit
    while time.time() < end:
        if not select.select([fd], [], [], quiet)[0]:
            if out:
                break
            continue
        try:
            data = os.read(fd, 65536)
        except OSError:
            break
        if not data:
            break
        out += data
    return out


def arrived(log: Path | None, start: int, text: str) -> bool:
    """Whether the session's own record has gained this text since `start`."""
    if not log:
        return False
    try:
        with open(log, "rb") as f:
            f.seek(start)
            new = f.read()
    except OSError:
        return False
    return any(json.dumps(text[:200], ensure_ascii=a)[1:-1].encode() in new for a in (False, True))


def claude_reply(s: dict, text: str) -> None:
    """Attach, paste, press Enter and detach, the way a person would, in a terminal nobody sees.

    `claude --bg --resume <id> "text"` looks simpler, but it starts a copy of a session that's
    still running. Must run in its own single-threaded process, because it forks.
    """
    now = claude_now(s)
    path = claude_job(s["short"]).get("linkScanPath")
    log = Path(path) if path else None
    start = log.stat().st_size if log and log.exists() else 0
    pid, fd = pty.fork()
    if pid == 0:
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 140, 0, 0))
        os.environ["TERM"] = "xterm-256color"
        try:
            os.execvp("claude", ["claude", "attach", s["short"]])
        finally:
            os._exit(127)
    try:
        # A busy session's spinner never goes quiet, so there the first moments have to do.
        if not (now["busy"] and drain(fd, 0.4, 1.5)) and not drain(fd, 0.4, 20):
            raise NotSent("Claude didn't open the session.")
        if not now["pid"]:  # a stopped session starts again when attached
            end = time.time() + 20
            while not now["pid"] and time.time() < end:
                drain(fd, 0.4, 1)
                now = claude_now(s)
        now = claude_now(s)  # again, right before typing: this check is the one that counts
        os.write(fd, b"\x1b[200~" + text.encode() + b"\x1b[201~")
        drain(fd, 0.2, 1)
        os.write(fd, b"\r")
        end = time.time() + 12
        while not arrived(log, start, text):
            if time.time() > end:
                raise NotSent("Couldn't confirm that it arrived. Open the session before sending again.")
            drain(fd, 0.1, 0.3)
            if not now["busy"] and claude_now(s)["busy"]:
                break
        os.write(fd, b"\x1a")  # detach; the session keeps running
        drain(fd, 0.5, 2)
    finally:
        os.close(fd)
        try:
            os.kill(pid, signal.SIGHUP)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


def codex_reply(s: dict, text: str) -> None:
    with CodexClient() as c:
        status = c.call("thread/read", {"threadId": s["id"]})["thread"].get("status") or {}
        if status.get("activeFlags"):
            raise NotSent(f"It's waiting for an approval or an answer. {OPEN_IT}")
        c.call("thread/resume", {"threadId": s["id"], "excludeTurns": True})
        c.call("turn/start", {"threadId": s["id"],
                              "input": [{"type": "text", "text": text, "text_elements": []}]})
        if status.get("type") == "active":
            return  # joins the turn that's already running
        # Codex drops a new turn if its client leaves before the message is recorded.
        c.s.settimeout(15)
        try:
            while True:
                msg = c.receive()
                p = msg.get("params") or {}
                if (msg.get("method") == "item/completed" and p.get("threadId") == s["id"]
                        and p["item"]["type"] == "userMessage"):
                    break
        except (TimeoutError, socket.timeout):
            raise NotSent("Codex didn't confirm it. Open the session before sending again.") from None
    with CodexClient() as c:
        if c.last_turn(s["id"]).get("status") == "interrupted":
            raise NotSent("Codex stopped before reading it. Send it again.")


def pane_reply(s: dict, text: str, pane: str) -> None:
    """For agents that only run in a herdr pane. herdr itself refuses while the agent is blocked."""
    if s["tool"] == "claude" and s.get("id"):
        claude_now(s)
    try:
        herdr.rpc("agent.prompt", target=pane, text=text)
    except herdr.HerdrError as e:
        raise NotSent(f"It's waiting for a choice. {OPEN_IT}" if e.code == "agent_blocked" else str(e)) from None


# ------------------------------------------------------------------ archive and delete

def refusal(action: str, s: dict, panes: list[str]) -> str | None:
    """Why this session can't be archived or deleted, or None if it can."""
    if action == "delete" and s["tool"] == "claude":
        return "Claude has no permanent delete. Press x to archive it; the conversation is kept."
    if action == "delete" and (s["tool"] != "codex" or not s.get("id")):
        return "Only Codex sessions can be deleted here. Press x to close it."
    if not s.get("background") and not panes:
        return "It's open in a terminal outside herdr. Exit it there first."
    return None


def verb(action: str, s: dict) -> str:
    """Without a record to move, as for Pi, or Claude in a plain terminal, archiving is only closing."""
    if action == "delete":
        return "Delete"
    return "Archive" if s.get("id") and (s.get("background") or s["tool"] == "codex") else "Close"


def question(action: str, s: dict, title: str, state: str, places: list[str]) -> str:
    """Name and y/n come first, so they stay visible however small the window is."""
    what = verb(action, s)
    notes = ["It's still working and will be stopped."] if state == "working" else []
    if places:
        notes.append(f"Also closes {' and '.join(places)}." if what != "Close" else f"Closes {' and '.join(places)}.")
    if action == "delete":
        notes.append("This can't be undone.")
    elif s.get("id"):
        notes.append("The conversation is kept.")
    if s["tool"] == "claude" and s.get("background"):
        notes.append("Its worktree, if it has one, is removed.")
    return f"{'Permanently delete' if action == 'delete' else what} “{clip(title, 30)}”? y/n  " + " ".join(notes)


def remove(action: str, s: dict) -> str:
    """Archive or delete the record. Returns what happened; raises RuntimeError if it didn't."""
    if s["tool"] == "claude":
        # Never pass the discard/force flags: claude refuses when the worktree has unsaved work.
        r = subprocess.run(["claude", "rm", s["short"]], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        if r.returncode:
            raise RuntimeError(f"run `claude rm {s['short']}` in a terminal for details. "
                               + (r.stderr.strip() or r.stdout.strip()))
        return f"Archived. To reopen: claude --resume {s['id']}"
    # Ask the daemon that has the thread loaded, so it also stops running it.
    with CodexClient() as c:
        c.call(f"thread/{action}", {"threadId": s["id"]})
    return "Deleted." if action == "delete" else f"Archived. To restore: codex unarchive {s['id']}"
