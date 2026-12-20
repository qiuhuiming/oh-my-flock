"""The bottom-left agent panel: which sessions it lists, in what order, and their text.

herdr only lists panes there, so a background session gets a placeholder: a tab running
session.py, which turns into the live session once it's focused.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import traceback
from pathlib import Path

import herdr
import store
import sources
import usage
from sources import DAY, collect
from text import clean, clip, short_dir

BLANK = "\u2800"  # renders empty but, unlike a space, survives herdr's trimming
ICON = {"blocked": "▲", "failed": "✗", "working": "●", "done": "✓"}  # anything else is ○
LOGO = {"claude": "\ue4c0", "codex": "\ue4c1", "agy": "\ue4c2", "pi": "\ue4c3"}  # Agent Icons font
SYMBOL = {"claude": "✻", "codex": "֎", "agy": "Λ", "pi": "π"}
RANK = {"blocked": 0, "failed": 1, "done": 2, "working": 3}
SHELF = "background"  # workspace for sessions whose folder has no workspace
SHELLS = {"sh", "bash", "zsh", "fish", "dash", "nu", "login"}
PLACEHOLDER = "Background session"  # pane title in herdr-plugin.toml; survives a herdr restart
TICK_S, POLL_S = 0.25, 3


# ------------------------------------------------------------------ what to show

def phase(state: str) -> str:
    return "needs" if state in ("blocked", "failed") else "working" if state == "working" else "rest"


def mark(s: dict) -> str:
    """Changes when there's something new to see. A hidden session stays hidden until then."""
    return f"{phase(s['state'])}:{s['ended']}"


def icons() -> dict[str, str]:
    return LOGO if store.load("options").get("logos") else SYMBOL


def tree_enabled() -> bool:
    return not store.load("options").get("flat")


def project(cwd: str) -> str:
    """The folder sessions are grouped under. A worktree belongs to its repository."""
    for part in ("/.worktrees/", "/.claude/worktrees/"):
        cwd = cwd.split(part)[0]
    return cwd.rstrip("/") or "/"


def wanted(s: dict, sessions: list[dict], hidden: dict, now: float) -> bool:
    """Whether a background session belongs in the panel."""
    if not s["background"] or hidden.get(s["id"]) == mark(s):
        return False
    if s["state"] in ("blocked", "working"):
        return True
    if now - s["updated"] > DAY:
        return False
    # Moving a session to the background can leave the original behind, idle, under the same name.
    return not any(f["parent"] == s["id"] and f["started"] > s["updated"] - 60 for f in sessions)


def tool_of(p: dict) -> str:
    """Placeholders are "claude-bg" to herdr: once a client has exited, it ignores "claude" there."""
    return (p.get("agent") or "").removesuffix("-bg")


def pane_sessions(panes: list[dict], sessions: list[dict], running: dict[str, str]) -> dict[str, str]:
    """Pane ID -> the session it shows.

    The title is the best witness: `claude agents` moves between sessions without telling herdr.
    Failing that, a placeholder and herdr's integrations record the ID, and `running` has what
    the panes' processes say, with "" for a pane where only a shell is left.
    """
    known = {s["id"] for s in sessions}
    named: dict[tuple, list[dict]] = {}
    for s in sessions:
        named.setdefault((s["tool"], clean(s["name"]).strip()), []).append(s)
    out = {}
    for p in panes:
        if not p.get("agent") or running.get(p["pane_id"]) == "":
            continue
        folder = p.get("foreground_cwd") or p.get("cwd")
        own = ((p.get("tokens") or {}).get("bg_sid") or (p.get("agent_session") or {}).get("value")
               or running.get(p["pane_id"]))
        hits = named.get((tool_of(p), pane_title(p)), [])
        if tool_of(p) == "codex":
            hits = [s for s in hits if s["cwd"] == folder]
        if len(hits) > 1:
            hits = [s for s in hits if s["id"] == own] or [s for s in hits if s["cwd"] == folder]
        if len(hits) == 1:
            out[p["pane_id"]] = hits[0]["id"]
        elif own in known:
            out[p["pane_id"]] = own
    return out


def pane_title(p: dict) -> str:
    title = p.get("terminal_title_stripped") or ""
    return title.rsplit(" | ", 1)[0] if tool_of(p) == "codex" else title  # "<name> | <folder>"


def is_placeholder(p: dict) -> bool:
    return "bg_sid" in (p.get("tokens") or {})


def is_live(p: dict) -> bool:
    """A placeholder that you've opened: it now runs the real client."""
    return "bg_live" in (p.get("tokens") or {})


def entry(p: dict | None, s: dict | None, names: dict) -> dict:
    """One line of the panel, or of the full list when the session has no pane."""
    pane = p or {}
    status = pane.get("agent_status")
    if s and phase(s["state"]) == "needs" and (is_placeholder(pane) or status != "working"):
        state = s["state"]  # herdr doesn't see a question asked in plain text
    elif s and (not p or is_placeholder(pane) or status == "unknown"):
        state = "working" if s["state"] == "working" else "done" if status == "done" else "idle"
    else:
        state = status if status in ICON else "idle"
    key = s["id"] if s else (pane.get("agent_session") or {}).get("value") or pane["terminal_id"]
    native = s["name"] if s else pane_title(pane) or pane.get("label") or "New session"
    tokens = pane.get("tokens") or {}
    return {"key": key, "session": s, "pane": pane.get("pane_id"), "tab": pane.get("tab_id"),
            "tool": s["tool"] if s else tool_of(pane), "title": names.get(key) or native, "native": native,
            "cwd": (s or {}).get("cwd") or pane.get("foreground_cwd") or pane.get("cwd") or "/",
            "state": state, "note": s["note"] if s else "", "updated": s["updated"] if s else 0,
            "mark": mark(s) if s else f"{phase(state)}:", "label": tokens.get("bg_label")}


def build(snap: dict, sessions: list[dict], running: dict[str, str], names: dict, hidden: dict,
          tree: bool) -> tuple[list[dict], list[str], dict[str, str]]:
    """The panel's entries in order, panes to leave out, and which session each pane shows."""
    space = {w["workspace_id"]: w["number"] for w in snap["workspaces"]}
    tab = {t["tab_id"]: t["number"] for t in snap["tabs"]}
    panes = sorted((p for p in snap["panes"] if p.get("agent")),
                   key=lambda p: (space.get(p["workspace_id"], 0), tab.get(p["tab_id"], 0)))
    owners = pane_sessions(panes, sessions, running)
    known = {s["id"]: s for s in sessions}
    # A session open in several panes is listed once: where you are, else a pane you opened.
    best: dict[str, dict] = {}
    for p in sorted(panes, key=lambda p: (not p["focused"], is_placeholder(p), not is_live(p))):
        if p["pane_id"] in owners:
            best.setdefault(owners[p["pane_id"]], p)
    entries, leave_out = [], []
    for p in panes:
        if running.get(p["pane_id"]) == "":
            leave_out.append(p["pane_id"])
            continue
        sid = owners.get(p["pane_id"])
        e = entry(p, known.get(sid), names)
        if (sid and best[sid] is not p) or hidden.get(e["key"]) == e["mark"]:
            leave_out.append(p["pane_id"])
        else:
            entries.append(e)
    return arrange(entries, tree), leave_out, owners


def arrange(entries: list[dict], tree: bool) -> list[dict]:
    """Tree: by project, in a steady order. Flat: whatever needs you first."""
    if not tree:
        return sorted(entries, key=lambda e: RANK.get(e["state"], 4))
    groups: dict[str, list[dict]] = {}
    for e in entries:
        groups.setdefault(project(e["cwd"]), []).append(e)
    return [e for g in groups.values() for e in g]


def headings(entries: list[dict], logos: dict[str, str]) -> dict[str, str]:
    """Project -> "▾ name  ✻2 ֎1". Same-named folders get their parent's name too."""
    tools: dict[str, dict[str, int]] = {}
    for e in entries:
        count = tools.setdefault(project(e["cwd"]), {})
        count[e["tool"]] = count.get(e["tool"], 0) + 1
    bases = [os.path.basename(p) for p in tools]
    order = list(SYMBOL)
    out = {}
    for path, count in tools.items():
        name = "~" if path == str(Path.home()) else os.path.basename(path) or "/"
        if bases.count(os.path.basename(path)) > 1:
            name = "/".join(path.rsplit("/", 2)[-2:])
        kinds = sorted(count, key=lambda t: order.index(t) if t in order else len(order))
        out[path] = f"▾ {name}  " + " ".join(f"{logos.get(t, '•')}{count[t]}" for t in kinds)
    return out


def question(e: dict) -> str:
    return e["note"] if phase(e["state"]) == "needs" else ""


def rows(entries: list[dict], tree: bool, logos: dict[str, str]) -> dict[str, dict[str, str | None]]:
    """Sidebar text per pane. None clears a token, and herdr drops a line without one.

    herdr indents every line of an entry except the first by two columns. An entry with a project
    heading starts one line earlier than the others, so the others get that indent added here.
    """
    out = {}
    heads = headings(entries, logos)
    for n, e in enumerate(entries):
        here = project(e["cwd"])
        first = n == 0 or project(entries[n - 1]["cwd"]) != here
        last = n == len(entries) - 1 or project(entries[n + 1]["cwd"]) != here
        number = str(n + 1) if n < 9 else " "
        title = f"{number} {ICON.get(e['state'], '○')} {logos.get(e['tool'], '•')} {e['title']}"
        edge = BLANK + " "
        if tree:
            title = ("" if first else BLANK * 2) + ("└ " if last else "├ ") + title
            edge = (BLANK if last else "│") + "     "
        ask = edge + question(e) if question(e) else None
        # The tree's headings have the folder already.
        meta = " · ".join(x for x in (e.get("usage"), "" if tree else short_dir(e["cwd"], 30)) if x)
        line = {"bg_group": heads[here] if tree and first else None, "bg_title": title,
                "bg_meta": edge + meta if meta else None, "bg_ask": ask}
        out[e["pane"]] = {k: clip(v, 76).strip() if v else None for k, v in line.items()}
        out[e["pane"]] |= {"bg_sort": f"{n:03}", "bg_hide": None}
    return out


# ------------------------------------------------------------------ herdr

def publish(snap: dict, entries: list[dict], leave_out: list[str], tree: bool) -> None:
    want = rows(entries, tree, icons())
    want.update({pane: {"bg_hide": "1"} for pane in leave_out})
    for p in snap["panes"]:
        have = p.get("tokens") or {}
        change = {k: v for k, v in want.get(p["pane_id"], {}).items() if have.get(k) != v}
        if change:
            try:
                herdr.set_tokens(p["pane_id"], change)
            except herdr.HerdrError:
                pass  # closed since the snapshot


def refresh(sessions: list[dict], running: dict[str, str]
            ) -> tuple[dict, list[dict], list[str], dict[str, str]]:
    """Bring the panel's text up to date."""
    snap, tree = herdr.snapshot(), tree_enabled()
    entries, leave_out, owners = build(snap, sessions, running, store.load("aliases"),
                                       store.load("hidden"), tree)
    for e in entries:
        e["usage"] = usage.line(e["session"], True) if e["state"] == "working" else ""
    publish(snap, entries, leave_out, tree)
    return snap, entries, leave_out, owners


def match_workspace(cwd: str, panes: list[dict]) -> str | None:
    """Workspace with a pane in cwd, or in the nearest directory above it."""
    best, best_len = None, -1
    for p in panes:
        base = (p.get("cwd") or "").rstrip("/")
        # A pane in $HOME or / would otherwise claim every project.
        if not base or base == str(Path.home()):
            if cwd.rstrip("/") != base:
                continue
        if (cwd == base or cwd.startswith(base + "/")) and len(base) > best_len:
            best, best_len = p["workspace_id"], len(base)
    return best


STATUS = {"needs": "blocked", "working": "working", "rest": "idle"}


def report(pane: str, s: dict) -> None:
    """Give a placeholder its row in the panel, and herdr's own alerts."""
    herdr.rpc("pane.report_agent", pane_id=pane, source=herdr.SOURCE, agent=s["tool"] + "-bg",
              state=STATUS[phase(s["state"])])


def mark_seen(pane: str, s: dict) -> None:
    """Turn "finished, not seen yet" into idle, as herdr does when you visit the tab."""
    herdr.rpc("pane.release_agent", pane_id=pane, source=herdr.SOURCE, agent=s["tool"] + "-bg")
    report(pane, s)


def in_step(p: dict, s: dict) -> bool:
    status = "idle" if p["agent_status"] == "done" else p["agent_status"]  # done = idle, not seen yet
    return tool_of(p) == s["tool"] and status == STATUS[phase(s["state"])]


def place(s: dict, title: str, snap: dict, open_now: bool = False) -> str:
    """Give a session a tab, in the background. Returns its pane."""
    cwd = s["cwd"] if os.path.isdir(s["cwd"]) else str(Path.home())
    space, spare = match_workspace(cwd, snap["panes"]), None
    if not space:
        space = next((w["workspace_id"] for w in snap["workspaces"] if w["label"] == SHELF), None)
    if not space:
        made = herdr.rpc("workspace.create", cwd=str(Path.home()), label=SHELF, focus=False)
        space, spare = made["workspace"]["workspace_id"], made["root_pane"]["pane_id"]
    env = {"ARGUS_SESSION": json.dumps({k: s[k] for k in ("tool", "id", "short", "name")})}
    if open_now:
        env["ARGUS_OPEN"] = "1"
    pane = herdr.rpc("plugin.pane.open", plugin_id=herdr.PLUGIN, entrypoint="session", placement="tab",
                     workspace_id=space, cwd=cwd, focus=False, env=env)["plugin_pane"]["pane"]
    label = clip(title, 24)
    # The row appears with the report, so it needs a text by then. The next refresh completes it.
    herdr.set_tokens(pane["pane_id"], {"bg_sid": s["id"], "bg_label": label, "bg_sort": "999",
                                       "bg_title": clip(f"{BLANK * 2}  {title}", 76)})
    herdr.rpc("tab.rename", tab_id=pane["tab_id"], label=label)  # before the report: alerts show it
    report(pane["pane_id"], s)
    if spare:
        herdr.rpc("pane.close", pane_id=spare)
    return pane["pane_id"]


def key_hint() -> str:
    """The shortcut that opens the list of agents, as the user's herdr config has it."""
    path = os.environ.get("HERDR_CONFIG_PATH") or Path(
        os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "herdr/config.toml"
    try:
        import tomllib  # Python 3.11+
        keys = tomllib.loads(Path(path).read_text()).get("keys", {})
    except (ImportError, OSError, ValueError):
        return "agents"
    for c in keys.get("command", []):
        if c.get("command") == f"{herdr.PLUGIN}.open":
            return str(c.get("key")).replace("prefix+", keys.get("prefix", "ctrl+b") + " ")
    return "agents"


def set_view() -> None:
    """Order the panel by our numbers and drop what's hidden, duplicates included."""
    herdr.rpc("agent.view.set", source=herdr.SOURCE, label=key_hint(),
              sort=[{"field": {"token": "bg_sort"}, "order": "asc"}],
              filter={"op": "not", "filter": {"op": "exists", "field": {"token": "bg_hide"}}})


# ------------------------------------------------------------------ archive and delete

def close_panes(panes: list[str]) -> None:
    """Close the panes that show a session, and a tab with its last pane."""
    for p in herdr.snapshot()["panes"]:
        if p["pane_id"] not in panes:
            continue
        try:
            if is_placeholder(p):  # the watcher closes it: one that just vanishes counts as hidden by you
                herdr.set_tokens(p["pane_id"], {"bg_gone": "1"})
            else:
                herdr.rpc("pane.close", pane_id=p["pane_id"])
        except herdr.HerdrError as e:
            if "not_found" not in (e.code or ""):  # else it's closed already
                raise


def processes(panes: list[str]) -> set[int]:
    return {x["pid"] for pane in panes for x in herdr.rpc("pane.process_info", pane_id=pane)
            ["process_info"].get("foreground_processes", []) if x.get("pid")}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def remove(action: str, s: dict, panes: list[str], wait_s: float = 15) -> str:
    """Archive, delete or just close a session, and close its panes. Raises RuntimeError if it can't."""
    why = sources.refusal(action, s, panes)
    if why:
        raise RuntimeError(why)
    if s.get("background"):  # first the session: if that's refused, its panes stay
        done = sources.remove(action, s)
        try:
            close_panes(panes)
        except herdr.HerdrError as e:
            raise RuntimeError(f"{done} But herdr didn't close its pane: {e}") from None
        return done
    # It lives in the pane, so it has to stop before its record can be moved.
    left = processes(panes)
    close_panes(panes)
    end = time.time() + wait_s
    while left := {pid for pid in left if alive(pid)}:
        if time.time() > end:
            raise RuntimeError(f"Its pane is closed, but process {min(left)} hasn't stopped.")
        time.sleep(0.1)
    if s["tool"] == "codex" and s.get("id"):
        return sources.remove(action, s)
    return "Closed." + (f" To reopen: claude --resume {s['id']}" if s["tool"] == "claude" and s.get("id") else "")


# ------------------------------------------------------------------ watcher

def server_file(kind: str) -> Path:
    """State that belongs to one herdr server."""
    store.STATE.mkdir(parents=True, exist_ok=True)
    return store.STATE / f"{kind}-{hashlib.sha256(herdr.SOCKET.encode()).hexdigest()[:12]}.json"


class Watcher:
    """Keeps the panel in step with the sessions. One runs per herdr server."""

    def __init__(self):
        self.found: dict[str, list[dict]] = {"claude": [], "codex": []}
        self.errors: dict[str, str] = {}
        self.running: dict[str, str] = {}  # pane -> session, according to its processes
        self.mine: dict[str, tuple[str, str]] = {}  # session -> (pane, workspace) of its placeholder
        self.polls, self.since = 0, {}  # session -> poll at which it lost its pane, or vanished
        self.told: dict[str, tuple] = {}  # pane -> what it showed and what we last reported

    @property
    def sessions(self) -> list[dict]:
        return self.found["claude"] + self.found["codex"]

    def poll(self) -> None:
        found, self.errors = collect()
        for tool in self.found:
            if tool not in self.errors:  # else keep the last good list, or its tabs would close
                self.found[tool] = [s for s in found if s["tool"] == tool]
        self.polls += 1
        snap = herdr.snapshot()
        owners = pane_sessions(snap["panes"], self.sessions, {})
        # herdr can go on calling a pane "claude", with an unknown state, after the client has quit.
        self.running = {p["pane_id"]: self.process_session(p["pane_id"]) for p in snap["panes"]
                        if p.get("agent") and not is_placeholder(p)
                        and (p["pane_id"] not in owners or p["agent_status"] == "unknown")}
        store.write(server_file("sessions"), json.dumps(
            {"sessions": self.sessions, "running": self.running, "errors": self.errors}))

    def process_session(self, pane: str) -> str | None:
        """The session a pane's command line or process ID points to, or "" if only a shell is left."""
        try:
            info = herdr.rpc("pane.process_info", pane_id=pane)["process_info"]
        except herdr.HerdrError:
            return None
        running = info.get("foreground_processes", [])
        if running and all((x.get("name") or "").lstrip("-") in SHELLS for x in running):
            return ""
        for x in running:
            argv = x.get("argv") or []
            for s in self.sessions:
                if x.get("pid") == s["pid"] or (argv[1:2] in (["attach"], ["resume"])
                                                and argv[2:3] in ([s["short"]], [s["id"]])):
                    return s["id"]
        return None

    def lasting(self, key: str, now: bool) -> bool:
        """True once something has held for two polls. Names and lists lag behind for a moment."""
        if not now:
            self.since.pop(key, None)
            return False
        return self.polls - self.since.setdefault(key, self.polls) >= 1

    def tick(self) -> None:
        snap, entries, leave_out, owners = refresh(self.sessions, self.running)
        panes = {p["pane_id"]: p for p in snap["panes"]}
        known = {s["id"]: s for s in self.sessions}
        places = {pane: owners.get(pane) or p["tokens"]["bg_sid"]
                  for pane, p in panes.items() if is_placeholder(p)}
        before, self.mine = self.mine, {
            sid: (pane, panes[pane]["workspace_id"]) for pane, sid in places.items()}
        hidden = self.update_hidden(before, snap, entries, owners, known)

        def over(s: dict) -> bool:
            return not wanted(s, self.sessions, hidden, time.time())

        for pane, sid in places.items():
            p, s = panes[pane], known.get(sid)
            gone = self.lasting(f"gone:{sid}", s is None)
            removed = "bg_gone" in p["tokens"]  # you archived or deleted it
            if removed or ((pane in leave_out or gone or (s and over(s))) and not p["focused"] and not is_live(p)):
                self.mine.pop(sid, None)  # so that this doesn't look like you closing it
                herdr.rpc("pane.close", pane_id=pane)
            elif s and not in_step(p, s):
                now = (p.get("agent"), p["agent_status"], s["state"])
                if self.told.get(pane) != now:  # herdr may ignore a report; don't repeat it
                    self.told[pane] = now
                    report(pane, s)
            else:
                self.told.pop(pane, None)

        names, shown = store.load("aliases"), set(owners.values())
        for s in self.sessions:
            key = f"new:{s['id']}"
            if self.lasting(key, s["id"] not in shown and not over(s)):
                try:
                    place(s, names.get(s["id"]) or s["name"], snap)
                except herdr.HerdrError:
                    self.since[key] = self.polls  # try again after the next poll, and go on
                    log_error()
        self.label_tabs(snap, entries)

    def update_hidden(self, before: dict, snap: dict, entries: list[dict], owners: dict[str, str],
                      known: dict[str, dict]) -> dict:
        hidden = store.load("hidden")
        marks = {sid: mark(s) for sid, s in known.items()} | {e["key"]: e["mark"] for e in entries}
        change = {k: None for k, m in hidden.items() if marks.get(k, m) != m}  # news: show it again
        # Closing a placeholder's tab means hide. If its whole workspace went too, it just moves.
        panes = {p["pane_id"] for p in snap["panes"]}
        spaces = {w["workspace_id"] for w in snap["workspaces"]}
        for sid, (pane, space) in before.items():
            if pane not in panes and space in spaces and sid in known and sid not in owners.values():
                change[sid] = marks[sid]
        if change:
            with store.edit("hidden") as hidden:
                for k, m in change.items():
                    if m:
                        hidden[k] = m
                    else:
                        hidden.pop(k, None)
        return hidden

    def label_tabs(self, snap: dict, entries: list[dict]) -> None:
        """Name a tab after its session, unless you've named the tab yourself."""
        tabs = {t["tab_id"]: t for t in snap["tabs"]}
        for e in entries:
            tab = tabs.get(e["tab"])
            if not tab or tab["pane_count"] != 1:
                continue
            named = e["title"] != e["native"]
            # Without a session, the title is only what the terminal says, and that changes a lot.
            want, have = clip(e["title"] if e["session"] or named else e["tool"], 24), tab["label"]
            ours = have == e["label"] or (e["session"] and have == clip(e["native"], 24)) or (
                have.isdigit() and named)
            if ours and have != want:
                try:
                    herdr.rpc("tab.rename", tab_id=e["tab"], label=want)
                    herdr.set_tokens(e["pane"], {"bg_label": want})
                except herdr.HerdrError:
                    pass  # closed since the snapshot

    def sweep(self) -> None:
        """After a herdr restart, old placeholders come back as bare shells. Remove them."""
        for p in herdr.snapshot()["panes"]:
            if p.get("label") == PLACEHOLDER and not is_placeholder(p):
                herdr.rpc("pane.close", pane_id=p["pane_id"])

    def close(self) -> None:
        """The plugin was disabled or unlinked: take its tabs and view with it."""
        for p in herdr.snapshot()["panes"]:
            if is_placeholder(p):
                herdr.rpc("pane.close", pane_id=p["pane_id"])
        herdr.rpc("agent.view.clear", source=herdr.SOURCE)

    def run(self) -> None:
        version, server, next_poll, misses = code_version(), None, 0.0, 0
        while misses < 20:  # herdr is gone: nothing left to feed
            try:
                if herdr.server_id() != server:  # a new herdr: whatever we had there is gone
                    self.mine, self.since, self.told = {}, {}, {}
                    self.sweep()
                    set_view()
                    server = herdr.server_id()
                if time.time() >= next_poll:
                    if code_version() != version:  # the plugin was updated: run the new version
                        os.execv(sys.executable, [sys.executable, str(Path(__file__).with_name("argus.py")), "watch"])
                    plugins = herdr.rpc("plugin.list", plugin_id=herdr.PLUGIN)["plugins"]
                    if not any(p.get("enabled", True) for p in plugins):
                        return self.close()
                    self.poll()
                    next_poll = time.time() + POLL_S
                self.tick()
                misses = 0
            except Exception as e:  # keep going: the panel is all you see of this process
                misses += 1
                if not isinstance(e, (ConnectionError, FileNotFoundError)) and "shutting down" not in str(e):
                    log_error()
            time.sleep(TICK_S)


def log_error() -> None:
    store.write(store.STATE / "last-error.txt", traceback.format_exc())


def code_version() -> float:
    return max(f.stat().st_mtime for f in Path(__file__).parent.glob("*.py"))
