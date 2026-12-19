"""The key bar for the bottom-left panel, and the full list of sessions.

herdr can't send keys to its sidebar. So while the panel's keys are on, this small popup reads them,
moves a ▶ in the panel itself, and shows the selected session's question with room to answer it.
"""
from __future__ import annotations

import codecs
import json
import os
import queue
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import tty
from pathlib import Path

import herdr
import panel
import sources
import store
from text import age, clean, clip, pad, plain, short_dir, width, wrap

RED, YELLOW, GREEN, BLUE = ("38;2;243;139;168", "38;2;249;226;175", "38;2;166;227;161", "38;2;137;180;250")
BOLD, DIM, REVERSE = "1", "2", "7"
COLOR = {"blocked": RED, "failed": RED, "working": YELLOW, "done": GREEN}
WIDE = {"？": "?", "、": "/", "　": " "}  # what a Chinese input method sends for these keys
NEW = (("claude", "Claude"), ("codex", "Codex"), ("agy", "Agy"), ("pi", "Pi"))
CURSOR = f"{herdr.SOURCE}:cursor"  # its own source, so that it alone expires if this process dies
KEYS = {"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left", "\x1bOA": "up",
        "\x1bOB": "down", "\x1bOC": "right", "\x1bOD": "left", "\x1b[H": "home", "\x1b[F": "end",
        "\x1b[1~": "home", "\x1b[4~": "end", "\x1b[3~": "delete", "\r": "enter", "\n": "newline",
        "\x7f": "backspace", "\x08": "backspace", "\t": "tab"}
HELP = """\
↑ ↓   move                      r   reply without opening it
1-9   jump to that number       e   alias, only in herdr (empty = original name)
enter open                      space   hide until something changes
n 1-4 new Claude, Codex, Agy, Pi in this folder
x     archive                   d   delete for good (Codex only)
t     tree or flat              a   all sessions, with hidden and older ones
i     logos or plain symbols    esc leave
▲ needs you   ● working   ✓ finished, not seen yet   ○ idle"""


def paint(text: str, *codes: str) -> str:
    return f"\x1b[{';'.join(codes)}m{text}\x1b[0m" if codes else text


class Terminal:
    """Raw keyboard input, and screens drawn in one write so they don't flicker."""

    def __enter__(self):
        self.fd, self.buf, self.last = sys.stdin.fileno(), "", None
        self.saved = termios.tcgetattr(self.fd)
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        tty.setraw(self.fd)
        os.write(1, b"\x1b[?2004h\x1b[?25l\x1b[2J")  # bracketed paste: pasted text isn't keystrokes
        return self

    def __exit__(self, *_):
        os.write(1, b"\x1b[?2004l\x1b[?25h\x1b[0m\x1b[2J\x1b[H")
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def fill(self, timeout: float) -> bool:
        if not select.select([self.fd], [], [], timeout)[0]:
            return False
        data = os.read(self.fd, 65536)
        if not data:
            raise EOFError
        self.buf += self.decode(data)
        return True

    def key(self, timeout: float) -> str | tuple[str, str] | None:
        """A key name, a character, ("paste", text), or None."""
        if not self.buf and not self.fill(timeout):
            return None
        while self.buf[0] == "\x1b":
            if self.buf.startswith("\x1b[200~"):
                while "\x1b[201~" not in self.buf and self.fill(2):
                    pass
                text, _, self.buf = self.buf[6:].partition("\x1b[201~")
                return "paste", text.replace("\r\n", "\n").replace("\r", "\n")
            m = re.match(r"\x1b(\[[0-9;?<=>]*[ -/]*[@-~]|O.|[^\[O])", self.buf)
            if m:
                self.buf = self.buf[m.end():]
                return KEYS.get(m.group(), "other")
            if not self.fill(0.03):  # nothing follows, so it was the Esc key
                alone, self.buf = self.buf == "\x1b", ""
                return "esc" if alone else "other"
        c, self.buf = self.buf[0], self.buf[1:]
        return KEYS.get(c) or (f"ctrl+{chr(ord(c) + 96)}" if c < " " else c)

    def draw(self, lines: list[str], cursor: tuple[int, int] | None) -> None:
        out = "".join(f"\x1b[{n + 1};1H{line}\x1b[K" for n, line in enumerate(lines))
        # The real cursor marks where you type, so an input method opens its window there.
        out += f"\x1b[J\x1b[{cursor[0] + 1};{cursor[1] + 1}H\x1b[?25h" if cursor else "\x1b[J\x1b[?25l"
        if out != self.last:
            os.write(1, f"\x1b[?2026h\x1b[?25l{out}\x1b[?2026l".encode())
            self.last = out


class Line:
    """A text field."""

    def __init__(self, text: str = ""):
        self.text, self.at = text, len(text)

    def press(self, k) -> None:
        a, b = self.text[:self.at], self.text[self.at:]
        if isinstance(k, tuple):
            a += "".join(c for c in k[1] if c == "\n" or c.isprintable())
        elif k == "backspace":
            a = a[:-1]
        elif k == "delete":
            b = b[1:]
        elif k in ("left", "right", "home", "end", "ctrl+a", "ctrl+e"):
            at = {"left": self.at - 1, "right": self.at + 1, "home": 0, "ctrl+a": 0}.get(k, len(self.text))
            self.at = max(0, min(len(self.text), at))
            return
        elif k == "ctrl+u":
            a = ""
        elif k == "ctrl+w":
            a = re.sub(r"\S*\s*$", "", a)
        elif k == "newline":
            a += "\n"
        elif len(k) == 1:
            a += k
        self.text, self.at = a + b, len(a)

    def show(self, cols: int, rows: int) -> tuple[list[str], tuple[int, int]]:
        """The text wrapped to the field, and where the cursor is. Keeps the cursor in view."""
        lines, at = [""], (0, 0)
        for n, c in enumerate(self.text + " "):
            if n == self.at:
                if width(lines[-1]) >= cols:
                    lines.append("")
                at = len(lines) - 1, width(lines[-1])
            if c == "\n":
                lines.append("")
            elif width(lines[-1] + c) > cols:
                lines.append(c)
            else:
                lines[-1] += c
        top = max(0, at[0] - rows + 1)
        return lines[top:top + rows], (at[0] - top, at[1])


class Card:
    def __init__(self, mode: str, here: str):
        self.mode, self.here = mode, here  # "bar" or "list"; the pane you were in
        self.sessions: list[dict] = []
        self.running: dict[str, str] = {}
        self.errors: dict[str, str] = {}
        self.snap: dict = {}
        self.entries: list[dict] = []
        self.picked: str | None = None
        self.ask: tuple | None = None  # what the footer is waiting for
        self.note: tuple[str, str] = ("", "")  # message and colour
        self.find = ""
        self.messages: dict[str, str] = {}  # session and state -> its last message
        self.handled: set[str] = set()  # answered or archived here; the lists catch up later
        self.removed: set[str] = set()
        self.done = threading.Event()
        self.results: queue.Queue = queue.Queue()
        self.sending, self.removing = 0, 0  # replies and removals that haven't finished
        self.close, self.loaded = False, False
        self.at: str | None = None  # the pane that has the panel's ▶, since when
        self.pointed = self.since = 0.0

    # -------------------------------------------------------------- data

    def load(self) -> None:
        try:
            data = json.loads(panel.server_file("sessions").read_text())
        except (OSError, ValueError):
            return  # the watcher is still starting
        if self.mode == "bar" or not self.sessions:
            self.sessions = data["sessions"]
        self.running, self.errors, self.loaded = data["running"], data["errors"], True
        self.snap, entries, *_ = panel.refresh(self.sessions, self.running)
        if self.mode == "list":
            names, inside = store.load("aliases"), {e["key"] for e in entries}
            entries += [panel.entry(None, s, names) for s in self.sessions if s["id"] not in inside]
            entries.sort(key=self.urgency)
            entries = panel.arrange(entries, True) if panel.tree_enabled() else entries
            words = self.find.lower().split()
            entries = [e for e in entries if all(
                w in f"{e['title']} {e['native']} {e['tool']} {e['cwd']}".lower() for w in words)]
        self.entries = [e for e in entries if e["key"] not in self.removed]

    def load_all(self) -> None:
        """The full list also has completed and older sessions, which the watcher doesn't read."""
        while not self.done.is_set():
            self.results.put(("sessions", *sources.collect(True)))
            self.done.wait(3)

    @staticmethod
    def urgency(e: dict) -> tuple:
        return panel.RANK.get(e["state"], 4), -e["updated"]

    def entry(self) -> dict | None:
        return next((e for e in self.entries if e["key"] == self.picked), None)

    def subject(self) -> dict | None:
        """The session on screen: the one you're answering or asked about, else the selected one."""
        return next((x for x in self.ask or () if isinstance(x, dict)), None) or self.entry()

    def placeholder(self, e: dict) -> bool:
        return any(p["pane_id"] == e["pane"] and panel.is_placeholder(p) for p in self.snap["panes"])

    def pick_first(self) -> None:
        """Start on what needs you most, else where you are."""
        waiting = [e for e in self.entries
                   if panel.RANK.get(e["state"], 4) <= 2 and e["key"] + e["mark"] not in self.handled]
        here = [e for e in self.entries if e["pane"] == self.here]
        first = min(waiting, key=self.urgency) if waiting else next(iter(here or self.entries), None)
        self.pick(first["key"] if first else None)

    def pick(self, key: str | None) -> None:
        if key != self.picked:
            self.leave()
            self.picked, self.since = key, time.time()
        if self.mode == "bar":
            self.point(self.entry())
            self.load()

    def leave(self) -> None:
        """You've read the selected session's result here, so it no longer counts as unseen."""
        e = self.entry()
        if self.mode == "bar" and e and e["state"] == "done" and time.time() - self.since > 1 and self.placeholder(e):
            panel.mark_seen(e["pane"], e["session"])

    def point(self, e: dict | None) -> None:
        """Put the panel's ▶ on this entry and nowhere else. It expires if this process is killed.

        It must always mark the session that the keys act on, also when the last one has left the list.
        """
        pane = e["pane"] if e else None
        marked = {p["pane_id"] for p in self.snap.get("panes", []) if "bg_cur" in (p.get("tokens") or {})}
        for old in (marked | {self.at}) - {pane, None}:
            self.mark(old, None)
        if pane:
            self.mark(pane, "1")
        self.at, self.pointed = pane, time.time()

    @staticmethod
    def mark(pane: str, value: str | None) -> None:
        try:
            herdr.set_tokens(pane, {"bg_cur": value}, CURSOR, ttl_ms=15000)
        except herdr.HerdrError:
            pass  # that pane just closed

    def message(self, e: dict) -> str:
        """The selected session's last message, read in the background."""
        key = e["key"] + e["mark"]
        if key not in self.messages:
            self.messages[key] = ""

            def read():
                try:
                    self.messages[key] = plain(sources.last_message(e["session"])).strip()
                except (OSError, RuntimeError, ValueError, KeyError):
                    pass
            threading.Thread(target=read, daemon=True).start()
        return self.messages[key]

    # -------------------------------------------------------------- keys

    def press(self, k) -> None:
        kind = self.ask[0] if self.ask else None
        if kind == "line":
            return self.press_line(k)
        if isinstance(k, tuple):
            return  # text pasted outside a field must not act as shortcuts
        e, ask, self.note, k = self.entry(), self.ask, ("", ""), WIDE.get(k, k)
        if kind == "confirm":
            self.ask = None
            if k in ("y", "Y"):  # only y confirms, and only for the session that was asked about
                self.remove(ask[1], ask[2])
            else:
                self.note = ("Cancelled.", DIM)
        elif kind == "new":
            self.ask = None
            if k in ("1", "2", "3", "4"):
                self.create(NEW[int(k) - 1][0])
        elif kind == "help":
            self.ask = None
        elif k in ("esc", "q", "ctrl+c"):
            self.close = True
        elif k in ("up", "k", "down", "j") and self.entries:
            at = self.entries.index(e) if e else 0
            self.pick(self.entries[(at + (1 if k in ("down", "j") else -1)) % len(self.entries)]["key"])
        elif k in tuple("123456789") and self.mode == "bar":
            self.load()  # the panel may have just been renumbered
            if int(k) <= len(self.entries):
                self.pick(self.entries[int(k) - 1]["key"])
        elif k == "n":
            self.ask = ("new",)
        elif k == "?":
            self.ask = ("help",)
        elif k == "t":
            with store.edit("options") as options:
                options["flat"] = not options.get("flat")
            self.load()
        elif k == "i":
            with store.edit("options") as options:
                options["logos"] = not options.get("logos")
            self.load()
        elif k == "a" and self.mode == "bar":
            subprocess.Popen([sys.executable, str(Path(__file__).with_name("argus.py")), "open", "--all"],
                             start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env={**os.environ, "ARGUS_PANE": self.here})
            self.close = True
        elif k == "/" and self.mode == "list":
            self.ask = ("line", "find", None, Line(self.find))
        elif e:
            self.press_entry(k, e)

    def press_entry(self, k: str, e: dict) -> None:
        s = e["session"]
        if k == "enter":
            self.open(e)
        elif k == "r":
            if s and s["menu"]:
                self.note = (f"It's showing a menu or a permission prompt. {sources.OPEN_IT}", RED)
            elif not e["pane"] and not s["background"]:
                self.note = ("It's open in a terminal outside herdr. Answer it there.", RED)
            else:
                self.ask = ("line", "reply", e, Line(store.load("drafts").get(e["key"], "")))
        elif k == "e":
            self.ask = ("line", "alias", e, Line(e["title"]))
        elif k == " ":
            with store.edit("hidden") as hidden:
                if hidden.get(e["key"]) == e["mark"]:
                    del hidden[e["key"]]
                    self.note = (f"Showing “{clip(e['title'], 30)}” again.", DIM)
                else:
                    hidden[e["key"]] = e["mark"]
                    self.note = (f"Hid “{clip(e['title'], 30)}” until something changes. It's still under a.", DIM)
            self.move_on(e)
        elif k in ("x", "d"):
            action = "archive" if k == "x" else "delete"
            why = sources.refusal(action, s or {"tool": e["tool"]})
            if why:
                self.note = (why, RED)
            else:
                self.ask = ("confirm", action, e)

    def press_line(self, k) -> None:
        _, purpose, e, line = self.ask
        if k in ("esc", "ctrl+c", "enter"):
            self.ask, self.note = None, ("", "")
        if purpose == "find":
            if k == "enter":
                return
            if k in ("esc", "ctrl+c"):
                line = Line()
            elif k != "newline":
                line.press(k)
            self.find = line.text
            self.load()
            self.pick_first()
        elif k in ("esc", "ctrl+c"):
            if purpose == "reply":
                store.set_draft(e["key"], line.text.strip())  # back when you press r again
        elif k != "enter":
            line.press(k)
        elif purpose == "alias":
            store.set_alias(e["key"], "" if line.text.strip() == e["native"] else clean(line.text).strip())
            self.load()
        elif line.text.strip():
            self.send(e, line.text.strip())

    # -------------------------------------------------------------- actions

    def move_on(self, e: dict) -> None:
        """After dealing with one session, go to the next that needs you."""
        self.handled.add(e["key"] + e["mark"])
        at = self.entries.index(e) if e in self.entries else 0
        left = [x for x in self.entries if x is not e]
        self.load()
        if self.mode == "list" and self.entry():
            return  # it's still listed here
        waiting = [x for x in self.entries if panel.RANK.get(x["state"], 4) <= 2
                   and x["key"] + x["mark"] not in self.handled]
        if waiting:
            self.pick(min(waiting, key=self.urgency)["key"])
        elif not self.entry():
            self.pick(left[min(at, len(left) - 1)]["key"] if left else None)

    def open(self, e: dict) -> None:
        self.point(None)
        self.picked = None
        if e["pane"]:
            herdr.rpc("agent.focus", target=e["pane"])  # herdr closes this popup on a focus change
        elif not e["session"]["background"]:
            self.picked = e["key"]
            self.note = ("It's open in a terminal outside herdr, so it can't be opened here.", RED)
            return
        else:
            with store.edit("hidden") as hidden:
                hidden.pop(e["key"], None)
            herdr.rpc("agent.focus", target=panel.place(e["session"], e["title"], self.snap, open_now=True))
        self.close = True

    def send(self, e: dict, text: str) -> None:
        job = json.dumps({"key": e["key"], "title": e["title"], "session": e["session"] or
                          {"tool": e["tool"], "background": False}, "pane": e["pane"], "text": text})
        child = subprocess.Popen([sys.executable, str(Path(__file__).with_name("argus.py")), "reply"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, start_new_session=True)
        child.stdin.write(job + "\n")
        child.stdin.flush()
        self.sending += 1

        def wait():
            try:
                error = json.loads(child.stdout.readline())["error"]
            except ValueError:
                error = "The sender stopped."
            self.results.put(("sent", e, error, child))
        threading.Thread(target=wait, daemon=True).start()
        self.move_on(e)

    def remove(self, action: str, e: dict) -> None:
        self.note = ("Archiving…" if action == "archive" else "Deleting…", DIM)
        self.removing += 1

        def work():
            try:
                self.results.put(("removed", e, sources.remove(action, e["session"]), None))
            except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as err:
                self.results.put(("removed", e, None, f"Couldn't {action} it: {err}"))
        threading.Thread(target=work, daemon=True).start()

    def create(self, tool: str) -> None:
        """A new agent in a new tab of the workspace and folder you came from."""
        pane, folder = self.origin()
        if not shutil.which(tool):
            self.note = (f"`{tool}` isn't installed.", RED)
            return
        self.point(None)
        made = herdr.rpc("tab.create", workspace_id=pane.get("workspace_id"), cwd=folder, label=tool, focus=False)
        new = made["root_pane"]["pane_id"]
        herdr.set_tokens(new, {"bg_label": tool})  # the tab takes the session's name later
        herdr.rpc("pane.send_input", pane_id=new, text=tool, keys=["enter"])
        herdr.rpc("tab.focus", tab_id=made["tab"]["tab_id"])
        self.close = True

    def origin(self) -> tuple[dict, str]:
        pane = next((p for p in self.snap.get("panes", []) if p["pane_id"] == self.here), {})
        return pane, pane.get("foreground_cwd") or pane.get("cwd") or str(Path.home())

    def take_results(self) -> None:
        while not self.results.empty():
            what, *rest = self.results.get()
            if what == "sessions":
                self.sessions, self.errors = rest
                self.load()
            elif what == "sent":
                e, error, child = rest
                self.sending -= 1
                try:
                    child.stdin.write("seen\n")  # else it raises an alert about a failure
                    child.stdin.close()
                except OSError:
                    pass
                if error:
                    self.handled.discard(e["key"] + e["mark"])
                    self.note = (f"Not sent to “{clip(e['title'], 24)}”: {error} "
                                 "Your text is kept: r tries again.", RED)
                else:
                    self.note = (f"Sent to “{clip(e['title'], 40)}”.", GREEN)
            else:
                e, good, bad = rest
                self.removing -= 1
                self.note = (good, GREEN) if good else (bad, RED)
                if bad:
                    self.close = False  # stay, so that you can read why
                if good:
                    self.removed.add(e["key"])
                    if self.placeholder(e):
                        try:  # the watcher closes it: a tab that just vanishes counts as hidden by you
                            herdr.set_tokens(e["pane"], {"bg_gone": "1"})
                        except herdr.HerdrError:
                            pass
                    self.move_on(e)

    # -------------------------------------------------------------- screen

    def screen(self, w: int, h: int) -> tuple[list[str], tuple[int, int] | None]:
        e, inner = self.subject(), w - 2
        foot, cursor = self.footer(inner)
        foot = foot[-max(1, h - 1):]
        room = h - len(foot)
        if self.ask and self.ask[0] == "help":
            body = [paint(line, DIM) for line in HELP.split("\n")]
        elif self.mode == "list":
            body = self.list_rows(inner, room)
        else:
            body = self.details(e, inner, room)
        body = body[:room] + [""] * (room - len(body))
        if cursor:
            cursor = cursor[0] + room, cursor[1] + 1
        return [" " + line for line in body + foot], cursor

    def details(self, e: dict | None, w: int, h: int) -> list[str]:
        if not e:
            text = "No Claude or Codex sessions here yet. n starts one." if self.loaded else "Loading…"
            return [paint(text, DIM)]
        right = f"{panel.icons().get(e['tool'], '•')} {e['tool']}"
        tree = panel.tree_enabled()
        if e in self.entries and len(
                panel.page(self.entries, tree, panel.panel_height(self.snap))) < len(self.entries):
            right = f"{self.entries.index(e) + 1}/{len(self.entries)} · {right}"  # the panel shows a part
        right += f" · {age(e['updated'])}" if e["updated"] else ""
        color = COLOR.get(e["state"], DIM)
        out = [paint(pad(f"{panel.ICON.get(e['state'], '○')} {e['title']}", w - width(right) - 1), BOLD, color)
               + " " + paint(right, DIM)]
        was = f" · was “{e['native']}”" if e["title"] != e["native"] else ""
        out.append(paint(clip(f"  {short_dir(e['cwd'], 60)}{was}", w), DIM))
        left = h - len(out) - 1
        if e["note"]:
            lines = wrap(e["note"], w - 2)[:max(1, min(3, left))]
            out += [paint("  " + line, BOLD if panel.phase(e["state"]) == "needs" else "0") for line in lines]
        if e["session"] and e["state"] != "working":
            text = self.message(e)
            if text and text != e["note"]:
                room = h - len(out) - 1
                lines = wrap(re.sub(r"\n\s*\n", "\n", text), w - 2)
                if len(lines) > room > 0:
                    lines = lines[:room - 1] + ["… enter opens it"]
                out += [paint("  " + line, DIM) for line in lines[:max(0, room)]]
        return out

    def list_rows(self, w: int, h: int) -> list[str]:
        hidden, logos = store.load("hidden"), panel.icons()
        out = [paint(f"All sessions · {len(self.entries)}", BOLD)
               + (paint(f"   /{self.find}", BLUE) if self.find else "")]
        out += [paint(clip(f"Can't read {tool} sessions: {err}", w), RED) for tool, err in self.errors.items()]
        if not self.entries:
            text = "Nothing matches." if self.find else "No sessions." if self.loaded else "Loading…"
            return out + [paint(text, DIM)]
        tree = panel.tree_enabled() and not self.find
        heads = panel.headings(self.entries, logos)
        lines, at = [], 0
        for n, e in enumerate(self.entries):
            here = panel.project(e["cwd"])
            if tree and (n == 0 or panel.project(self.entries[n - 1]["cwd"]) != here):
                lines.append(paint(clip(heads[here], w), BOLD, BLUE))
            if e["key"] == self.picked:
                at = len(lines)
            flags = "hidden" if hidden.get(e["key"]) == e["mark"] else "elsewhere" \
                if e["session"] and not e["session"]["background"] and not e["pane"] else ""
            tail = f"{pad(flags, 9)} {logos.get(e['tool'], '•')} {pad(e['tool'], 6)} " + \
                   ("" if tree else pad(os.path.basename(e["cwd"].rstrip("/")), 18) + " ") + \
                   f"{age(e['updated']) if e['updated'] else '':>4}"
            name = ("  " if tree else "") + f"{panel.ICON.get(e['state'], '○')} {e['title']}"
            if e["note"] and w > 100:
                name = pad(name, (w - width(tail)) // 2) + "  " + e["note"]
            line = pad(name, w - width(tail) - 1) + " " + tail
            color = COLOR.get(e["state"])
            lines.append(paint(line, *([color] if color else [DIM]), *([REVERSE] if e["key"] == self.picked else [])))
        room = h - len(out) - 1
        top = max(0, min(at - room // 2, len(lines) - room))
        return out + lines[top:top + room]

    def footer(self, w: int) -> tuple[list[str], tuple[int, int] | None]:
        kind = self.ask[0] if self.ask else None
        if kind == "line":
            _, purpose, e, line = self.ask
            label = {"reply": "Reply: ", "alias": "Name in herdr: ", "find": "Find: "}[purpose]
            tip = {"reply": "enter sends it · esc keeps it as a draft",
                   "alias": "enter saves · empty goes back to the original name · esc cancels",
                   "find": "enter keeps the filter · esc clears it"}[purpose]
            lines, (row, col) = line.show(w - width(label), 4)
            shown = [(paint(label, BOLD, BLUE) if n == 0 else " " * width(label)) + clean(text)
                     for n, text in enumerate(lines)]
            return [*shown, paint(clip(tip, w), DIM)], (row, col + width(label))
        if kind == "confirm":
            text = sources.question(self.ask[1], self.ask[2]["session"], self.ask[2]["title"])
            return [paint(line, BOLD, RED) for line in wrap(text, w)], None
        if kind == "new":
            logos, folder = panel.icons(), self.origin()[1]
            kinds = "   ".join(f"{n} {logos[t]} {name}" for n, (t, name) in enumerate(NEW, 1))
            return [paint(clip(f"New session in {short_dir(folder, 50)}", w), BOLD),
                    paint(clip(f"{kinds}   esc back", w), BLUE)], None
        if kind == "help":
            return [paint("any key goes back", DIM)], None
        keys = "↑↓ move  enter open  r reply  e alias  space hide  x archive  n new  "
        keys += "a all  ? help" if self.mode == "bar" else "/ find  ? help  esc close"
        note, color = self.note
        if self.sending and not note:
            note, color = "Sending…", DIM
        elif self.errors and not note and self.mode == "bar":
            note, color = " ".join(f"Can't read {t} sessions: {err}" for t, err in self.errors.items()), RED
        return [paint(line, color) for line in wrap(note, w)[:3] if note] + \
               [paint(line, DIM) for line in wrap(keys, w)], None

    # -------------------------------------------------------------- loop

    def run(self) -> None:
        if self.mode == "list":
            threading.Thread(target=self.load_all, daemon=True).start()
        signal.signal(signal.SIGHUP, lambda *_: sys.exit())  # closed with the mouse: still clean up
        with Terminal() as t:
            try:
                while not self.close or self.removing:  # it's only done once the session is gone
                    self.load()
                    if not self.entry() and self.entries and not self.ask:
                        self.pick_first()
                    if self.mode == "bar" and time.time() - self.pointed > 5:
                        self.point(self.entry())
                    self.take_results()
                    size = os.get_terminal_size()
                    t.draw(*self.screen(size.columns, size.lines))
                    k = t.key(0.2)
                    while k is not None and not self.close:
                        try:
                            self.press(k)
                        except herdr.HerdrError as err:
                            self.note = (f"herdr: {err}", RED)
                        k = t.key(0)
            except EOFError:
                pass
            finally:
                self.done.set()
                self.leave()
                self.point(None)


def main() -> None:
    Card(os.environ.get("ARGUS_MODE", "bar"), os.environ.get("ARGUS_PANE", "")).run()
