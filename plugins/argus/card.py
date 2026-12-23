"""The list of agents: a popup with a tree of sessions, and room to read and answer the selected one.

herdr can't send keys or right clicks from its sidebar to a plugin, so everything you do to a session
happens here, with the keyboard or the mouse.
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
import repo
import sources
import store
import usage
from text import age, clean, clip, pad, plain, short_dir, width, wrap

RED, YELLOW, GREEN, BLUE = ("38;2;243;139;168", "38;2;249;226;175", "38;2;166;227;161", "38;2;137;180;250")
BOLD, DIM, REVERSE = "1", "2", "7"
COLOR = {"blocked": RED, "failed": RED, "working": YELLOW, "done": GREEN}
WIDE = {"？": "?", "、": "/", "　": " "}  # what a Chinese input method sends for these keys
BUTTONS = {0: "left", 2: "right", 64: "wheel up", 65: "wheel down"}
NEW = (("claude", "Claude"), ("codex", "Codex"), ("agy", "Agy"), ("pi", "Pi"))
KEYS = {"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left", "\x1bOA": "up",
        "\x1bOB": "down", "\x1bOC": "right", "\x1bOD": "left", "\x1b[H": "home", "\x1b[F": "end",
        "\x1b[1~": "home", "\x1b[4~": "end", "\x1b[3~": "delete", "\r": "enter", "\n": "newline",
        "\x7f": "backspace", "\x08": "backspace", "\t": "tab"}
HINTS = (("↑↓", "move"), ("←→", "fold"), ("enter", "open"), ("r", "reply"), ("p", "pin"), ("e", "rename"),
         ("x", "archive"), ("d", "delete"), ("m", "menu"), ("n", "new"), ("a", "all"), ("/", "search"), ("?", "help"))
HELP = """\
↑ ↓   move                      r   reply without opening it
1-9   jump to that number       e   rename, only in herdr (empty = original name)
enter open                      space   hide until something changes
← →   fold, unfold              x   archive, and close its panes
a     active or all             d   delete for good, and close its panes (Codex only)
/     search                    m   menu
t     tree or flat              n 1-4   new Claude, Codex, Agy, Pi in this folder
i     logos or plain symbols    esc, ctrl+a   close
p     pin or unpin this session ⭐

Mouse: click selects or folds, double-click opens, right-click has the menu, the wheel scrolls.
▲ needs you   ✗ failed   ● working   ✓ finished, not seen yet
◉ idle   ○ inactive for over 8h
Active: the first four states and the session you're in."""


def paint(text: str, *codes: str) -> str:
    return f"\x1b[{';'.join(codes)}m{text}\x1b[0m" if codes else text


def session_style(e: dict, title: bool = False) -> tuple[str, ...]:
    if e["state"] == "idle" and not e["inactive"]:
        return (BOLD,)
    color = COLOR.get(e["state"], DIM)
    return (BOLD, color) if title else (color,)


def hints(w: int) -> list[str]:
    """The key line, with the keys in colour. Goes on in a new line between two keys, never inside one."""
    lines, used = [[]], 0
    for key, what in HINTS:
        size = width(f"{key} {what}")
        if used and used + 2 + size > w:
            lines.append([])
            used = 0
        lines[-1].append(f"{paint(key, BOLD, BLUE)} {paint(what, DIM)}")
        used += size + (2 if used else 0)
    return ["  ".join(line) for line in lines]


class Terminal:
    """Raw keyboard input, and screens drawn in one write so they don't flicker."""

    def __enter__(self):
        self.fd, self.buf, self.last = sys.stdin.fileno(), "", None
        self.saved = termios.tcgetattr(self.fd)
        self.decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        tty.setraw(self.fd)
        # Bracketed paste, so that pasted text isn't keystrokes, and mouse buttons.
        os.write(1, b"\x1b[?2004h\x1b[?1000h\x1b[?1006h\x1b[?25l\x1b[2J")
        return self

    def __exit__(self, *_):
        os.write(1, b"\x1b[?1000l\x1b[?1006l\x1b[?2004l\x1b[?25h\x1b[0m\x1b[2J\x1b[H")
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def fill(self, timeout: float) -> bool:
        if not select.select([self.fd], [], [], timeout)[0]:
            return False
        data = os.read(self.fd, 65536)
        if not data:
            raise EOFError
        self.buf += self.decode(data)
        return True

    def key(self, timeout: float) -> str | tuple | None:
        """A key name, a character, ("paste", text), ("mouse", button, column, row), or None."""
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
                click = re.fullmatch(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])", m.group())
                if click:
                    button = BUTTONS.get(int(click[1])) if click[4] == "M" else None  # m is the release
                    return "mouse", button, int(click[2]) - 1, int(click[3]) - 1
                return KEYS.get(m.group(), "other")
            if not self.fill(0.03):  # nothing follows, so it was the Esc key
                alone, self.buf = self.buf == "\x1b", ""
                return "esc" if alone else "other"
        c, self.buf = self.buf[0], self.buf[1:]
        return KEYS.get(c) or (f"ctrl+{chr(ord(c) + 96)}" if c < " " else c)

    def draw(self, lines: list[str], cursor: tuple[int, int] | None, over: list[tuple[int, int, str]] = ()
             ) -> None:
        """Lines from the top, then what lies over them, as (row, column, text)."""
        out = "".join(f"\x1b[{n + 1};1H{line}\x1b[K" for n, line in enumerate(lines))
        out += "".join(f"\x1b[{row + 1};{col + 1}H{text}" for row, col, text in over)
        # The real cursor marks where you type, so an input method opens its window there.
        out += f"\x1b[{cursor[0] + 1};{cursor[1] + 1}H\x1b[?25h" if cursor else "\x1b[?25l"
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
    def __init__(self, here: str):
        self.here = here  # the pane you were in
        self.all = False  # else only the active ones
        self.sessions: list[dict] = []
        self.older: list[dict] | None = None  # every session, once you've asked for them
        self.errors: dict[str, str] = {}
        self.snap: dict = {}
        self.owners: dict[str, str] = {}  # pane -> the session it shows
        self.entries: list[dict] = []  # what the list holds, folded or not
        self.rows: list[tuple[str, dict | None]] = []  # what it shows: (key, entry), or (project, None)
        self.total = 0
        self.kept: set[str] = set()  # listed as active before: they stay while this is open
        self.picked: str | None = None
        self.ask: tuple | None = None  # what the footer or the menu is waiting for
        self.note: tuple[str, str] = ("", "")  # message and colour
        self.find = ""
        self.messages: dict[str, str] = {}  # session and state -> its last message
        self.facts: dict[tuple, tuple[str, float]] = {}  # question -> answer, and when to ask again
        self.handled: set[str] = set()  # answered or archived here; the lists catch up later
        self.removed: set[str] = set()
        self.done = threading.Event()
        self.results: queue.Queue = queue.Queue()
        self.sending = 0  # replies that haven't arrived
        self.close, self.loaded = False, False
        self.since = 0.0  # when the selection last moved
        self.top, self.follow = 0, True  # first row in sight; whether to keep the selection in sight
        self.spots: dict[int, str] = {}  # screen line -> key of the row there
        self.clicked: tuple[str | None, float] = (None, 0.0)
        self.box = (0, 0, 0, 0)  # where the menu is: row, column, height, width

    # -------------------------------------------------------------- data

    def load(self) -> None:
        try:
            data = json.loads(panel.server_file("sessions").read_text())
        except (OSError, ValueError):
            return  # the watcher is still starting
        self.sessions, self.errors, self.loaded = data["sessions"], data["errors"], True
        if self.older is not None:
            fresh = {sources.session_key(s) for s in self.sessions}
            self.sessions += [s for s in self.older if sources.session_key(s) not in fresh]
        self.snap, names, hidden = herdr.snapshot(), store.load("aliases"), store.load("hidden")
        listed, leave_out, self.owners = panel.build(self.snap, self.sessions, data["running"], names, hidden,
                                                     panel.tree_enabled())
        for n, e in enumerate(listed, 1):
            e["number"] = n  # as in the sidebar
        self.arrange(listed, listed + self.rest(listed, leave_out, names))

    def rest(self, listed: list[dict], leave_out: list[str], names: dict) -> list[dict]:
        """What the sidebar doesn't list: hidden, older, or open outside herdr."""
        inside = {e["key"] for e in listed}
        known = {sources.session_key(s): s for s in self.sessions}
        out = {}
        for p in self.snap["panes"]:
            sid = self.owners.get(p["pane_id"])
            if p["pane_id"] in leave_out and sid != "":
                e = panel.entry(p, known.get(sid), names, sid)
                out.setdefault(e["key"], e)
        for s in self.sessions:
            out.setdefault(sources.session_key(s), panel.entry(None, s, names))
        return sorted((e for k, e in out.items() if k not in inside), key=self.urgency)

    def arrange(self, listed: list[dict], everything: list[dict]) -> None:
        everything = [e for e in everything if e["key"] not in self.removed]
        self.total = len(everything)
        self.kept |= {e["key"] for e in listed if e["state"] in panel.RANK or e["pane"] == self.here}
        entries = everything if self.all else [e for e in listed if e["key"] in self.kept
                                               and e["key"] not in self.removed]
        tree = panel.tree_enabled()
        words = self.find.lower().split()
        self.entries = [e for e in panel.arrange(entries, tree) if all(
            w in f"{e['title']} {e['native']} {e['tool']} {e['cwd']}".lower() for w in words)]
        panel.apply_pins(self.entries)
        self.rows, folded = [], self.folded()
        for e in self.entries:
            here = panel.project(e["cwd"])
            if self.grouped() and (here, None) not in self.rows:
                self.rows.append((here, None))
            if not self.grouped() or here not in folded:
                self.rows.append((e["key"], e))

    def grouped(self) -> bool:
        return panel.tree_enabled() and not self.find

    @staticmethod
    def folded() -> list[str]:
        return store.load("options").get("folded") or []

    def fold(self, path: str, shut: bool) -> None:
        with store.edit("options") as options:
            options["folded"] = sorted(set(options.get("folded") or []) - {path} | ({path} if shut else set()))
        self.load()

    def load_all(self) -> None:
        """Completed and older sessions too, which the watcher doesn't read."""
        while not self.done.is_set():
            self.results.put(("sessions", sources.collect(True)[0]))
            self.done.wait(3)

    def show_all(self, on: bool) -> None:
        if on and self.older is None:
            self.older = []
            threading.Thread(target=self.load_all, daemon=True).start()
        self.all = on
        self.load()
        if self.picked not in [key for key, _ in self.rows]:
            self.pick_first()
        self.follow = True

    @staticmethod
    def urgency(e: dict) -> tuple:
        return panel.RANK.get(e["state"], 4), -e["updated"]

    def entry(self) -> dict | None:
        return next((e for key, e in self.rows if key == self.picked), None)

    def subject(self) -> dict | None:
        """The session on screen: the one you're answering or asked about, else the selected one."""
        return next((x for x in self.ask or () if isinstance(x, dict)), None) or self.entry()

    def placeholder(self, e: dict) -> bool:
        return any(p["pane_id"] == e["pane"] and panel.is_placeholder(p) for p in self.snap["panes"])

    def waiting(self) -> dict | None:
        """The session that needs you most."""
        return min((e for _, e in self.rows if e and panel.RANK.get(e["state"], 4) <= 2
                    and e["key"] + e["mark"] not in self.handled), key=self.urgency, default=None)

    def pick_first(self) -> None:
        """Start on what needs you most, else where you are."""
        first = self.waiting() or next((e for _, e in self.rows if e and e["pane"] == self.here), None) \
            or next((e for _, e in self.rows if e), None)
        self.pick(first["key"] if first else self.rows[0][0] if self.rows else None)

    def pick(self, key: str | None) -> None:
        if key != self.picked:
            self.leave()
            self.picked, self.since = key, time.time()
        self.follow = True

    def leave(self) -> None:
        """You've read the selected session's result here, so it no longer counts as unseen."""
        e = self.entry()
        if e and e["state"] == "done" and time.time() - self.since > 1 and self.placeholder(e):
            try:
                panel.mark_seen(e["pane"], e["session"])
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

    def fresh(self, key: tuple, every: float, read) -> str:
        """What `read` last answered. Asks again in the background once that's `every` seconds old."""
        value, due = self.facts.get(key, ("", 0.0))
        if time.time() >= due:
            self.facts[key] = value, float("inf")  # one at a time

            def run():
                start, new = time.time(), value
                try:
                    new = read()
                except Exception:  # keep the last answer; it's only there to look at
                    pass
                took = time.time() - start
                self.facts[key] = new, time.time() + max(every, 10 * took)  # easy on a huge repository
            threading.Thread(target=run, daemon=True).start()
        return value

    def usage(self, e: dict) -> str:
        working = e["state"] == "working"
        return self.fresh(("usage", e["key"], working), 1, lambda: usage.line(e["session"], working))

    def where(self, folder: str, more: str, w: int) -> list[str]:
        """Where it works: the real path, and what git says."""
        git = self.fresh(("git", folder), 3, lambda: repo.describe(folder))
        return [paint("  " + line, DIM) for line in wrap(os.path.realpath(folder) + more, w - 2)
                + (wrap(git, w - 2) if git else [])]

    # -------------------------------------------------------------- keys

    def press(self, k) -> None:
        kind = self.ask[0] if self.ask else None
        if isinstance(k, tuple) and k[0] == "mouse":
            return self.mouse(*k[1:])
        if kind == "line":
            return self.press_line(k)
        if isinstance(k, tuple):
            return  # text pasted outside a field must not act as shortcuts
        e, ask, self.note, k = self.entry(), self.ask, ("", ""), WIDE.get(k, k)
        keys = [key for key, _ in self.rows]
        if kind == "confirm":
            self.ask = None
            if k in ("y", "Y"):  # only y confirms, and only for the session that was asked about
                self.remove(*ask[1:4])
            else:
                self.note = ("Cancelled.", DIM)
        elif kind == "menu":
            self.press_menu(k)
        elif kind == "new":
            self.ask = None
            if k in ("1", "2", "3", "4"):
                self.create(NEW[int(k) - 1][0])
        elif kind == "help":
            self.ask = None
        elif k in ("esc", "q", "ctrl+c", "ctrl+a"):
            self.close = True
        elif k in ("up", "k", "down", "j") and keys:
            at = keys.index(self.picked) if self.picked in keys else 0
            self.pick(keys[(at + (1 if k in ("down", "j") else -1)) % len(keys)])
        elif k in tuple("123456789"):
            self.pick(next((x["key"] for _, x in self.rows if x and x.get("number") == int(k)), self.picked))
        elif k in ("a", "A"):
            self.show_all(not self.all)
        elif k == "n":
            self.ask = ("new",)
        elif k == "?":
            self.ask = ("help",)
        elif k in ("t", "i"):
            with store.edit("options") as options:
                name = "flat" if k == "t" else "logos"
                options[name] = not options.get(name)
            self.load()
        elif k == "/":
            self.show_all(True)
            self.ask = ("line", "find", None, Line(self.find))
        elif e and k == "left" and self.grouped():
            path = panel.project(e["cwd"])
            self.fold(path, True)
            self.pick(path)
        elif e:
            self.press_entry(k, e)
        elif self.picked in keys and k in ("left", "right", "enter", " "):  # a project
            self.fold(self.picked, k == "left" or k != "right" and self.picked not in self.folded())

    def press_entry(self, k: str, e: dict) -> None:
        s = e["session"]
        if k == "enter":
            self.open(e)
        elif k == "m":
            row = next((y for y, key in self.spots.items() if key == e["key"]), 0)
            self.ask = ("menu", e, 0, (row + 1, 6))
        elif k == "r":
            if s and s["menu"]:
                self.note = (f"It's showing a menu or a permission prompt. {sources.OPEN_IT}", RED)
            elif not e["pane"] and not s["background"]:
                self.note = ("It's open in a terminal outside herdr. Answer it there.", RED)
            else:
                self.ask = ("line", "reply", e, Line(store.load("drafts").get(e["key"], "")))
        elif k == "p":
            with store.edit("pins") as pins:
                if e["key"] in pins:
                    del pins[e["key"]]
                else:
                    pins[e["key"]] = True
            self.load()
        elif k == "e":
            self.ask = ("line", "alias", e, Line(e["title"]))
        elif k == " ":
            with store.edit("hidden") as hidden:
                if panel.is_hidden(hidden, e):
                    del hidden[e["key"]]
                    self.note = (f"Showing “{clip(e['title'], 30)}” again.", DIM)
                else:
                    hidden[e["key"]] = e["mark"]
                    self.note = (f"Hid “{clip(e['title'], 30)}” until something changes. It's still under a.", DIM)
            self.move_on(e)
        elif k in ("x", "d"):
            action, panes = "archive" if k == "x" else "delete", self.panes(e)
            why = sources.refusal(action, self.record(e), panes)
            if why:
                self.note = (why, RED)
            else:
                self.ask = ("confirm", action, e, panes)

    def menu(self, e: dict) -> list[tuple[str, str]]:
        hidden = panel.is_hidden(store.load("hidden"), e)
        items = [("enter", "Open"), ("r", "Reply"), ("p", "Unpin" if e["pinned"] else "Pin ⭐"),
                 ("e", "Rename"), (" ", "Show" if hidden else "Hide"), ("x", sources.verb("archive", self.record(e)))]
        return items + ([("d", "Delete")] if e["tool"] == "codex" and e["session"] else [])

    def press_menu(self, k: str) -> None:
        _, e, at, spot = self.ask
        items = self.menu(e)
        self.ask = None
        if k in ("up", "k", "down", "j"):
            self.ask = ("menu", e, (at + (1 if k in ("down", "j") else -1)) % len(items), spot)
        elif k == "enter":
            self.press_entry(items[at][0], e)
        elif k in [key for key, _ in items]:
            self.press_entry(k, e)

    def mouse(self, button: str | None, x: int, y: int) -> None:
        kind, key = self.ask[0] if self.ask else None, self.spots.get(y)
        if button is None or kind in ("line", "confirm", "new"):
            return  # a click must not throw away a reply, nor answer for you
        if button.startswith("wheel"):
            if not kind:
                self.top, self.follow = self.top + (3 if button == "wheel down" else -3), False
            return
        ask, self.ask, self.note = self.ask, None, ("", "")
        if kind == "menu":
            row, col, height, wide = self.box
            if row <= y < row + height and col <= x < col + wide:
                items = self.menu(ask[1])
                if button == "left" and 0 < y - row <= len(items):
                    self.press_entry(items[y - row - 1][0], ask[1])
                else:
                    self.ask = ask  # its border
                return
            if button == "left":
                return  # a click beside the menu only closes it
        if key is None or kind == "help":
            return
        last, self.clicked = self.clicked, (key, time.time())
        self.pick(key)
        self.follow = False  # the row is in sight, and mustn't move from under the mouse
        e = self.entry()
        if button == "right":
            self.clicked = (None, 0.0)
            if e:
                self.ask = ("menu", e, -1, (y, x + 1))
        elif not e:
            self.fold(key, key not in self.folded())
        elif last[0] == key and time.time() - last[1] < 0.5:
            self.open(e)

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

    @staticmethod
    def record(e: dict) -> dict:
        """The session, or what stands for it if only its pane is known."""
        return e["session"] or {"tool": e["tool"], "background": False}

    def panes(self, e: dict) -> list[str]:
        """Every pane that shows this session."""
        return [p["pane_id"] for p in self.snap.get("panes", [])
                if p["pane_id"] == e["pane"] or self.owners.get(p["pane_id"]) == e["key"]]

    def places(self, panes: list[str]) -> list[str]:
        """What closing these panes takes away, in words."""
        tabs = {t["tab_id"]: t for t in self.snap.get("tabs", [])}
        found = [tabs.get(p["tab_id"], {}) for p in self.snap.get("panes", []) if p["pane_id"] in panes]
        if len(found) > 2:
            return [f"{len(found)} panes that show it"]
        return [("its tab" if t.get("pane_count") == 1 else "its pane in the tab")
                + f" “{clip(t.get('label') or '', 24)}”" for t in found]

    def move_on(self, e: dict) -> None:
        """After dealing with one session, go to the next that needs you."""
        self.handled.add(e["key"] + e["mark"])
        before = [key for key, _ in self.rows]
        self.load()
        left = [key for key, _ in self.rows]
        if self.all and self.entry():
            return  # it's still listed here
        following = self.waiting()
        if following:
            self.pick(following["key"])
        elif self.picked not in left or self.picked == e["key"]:
            at = before.index(e["key"]) if e["key"] in before else 0
            near = [key for key in before[at + 1:] + before[:at][::-1] if key in left]
            self.pick(near[0] if near else None)

    def open(self, e: dict) -> None:
        if e["pane"]:
            self.picked = None
            herdr.rpc("agent.focus", target=e["pane"])  # herdr closes this popup on a focus change
        elif not e["session"]["background"]:
            self.note = ("It's open in a terminal outside herdr, so it can't be opened here.", RED)
            return
        else:
            with store.edit("hidden") as hidden:
                hidden.pop(e["key"], None)
            herdr.rpc("agent.focus", target=panel.place(e["session"], e["title"], self.snap, open_now=True))
        self.close = True

    def hand_over(self, do: str, e: dict, **more) -> None:
        """Have it done by a process of its own, which goes on if this popup closes."""
        job = {"do": do, "key": e["key"], "title": e["title"], "session": self.record(e), **more}
        child = subprocess.Popen([sys.executable, str(Path(__file__).with_name("argus.py")), "work"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, start_new_session=True)
        child.stdin.write(json.dumps(job) + "\n")
        child.stdin.flush()

        def wait():
            try:
                result = json.loads(child.stdout.readline())
            except ValueError:
                result = {"error": "The process that does this stopped."}
            self.results.put(("finished", do, e, result.get("note"), result["error"], child))
        threading.Thread(target=wait, daemon=True).start()

    def send(self, e: dict, text: str) -> None:
        self.sending += 1
        self.hand_over("reply", e, pane=e["pane"], text=text)
        self.move_on(e)

    def remove(self, action: str, e: dict, panes: list[str]) -> None:
        self.note = ({"Archive": "Archiving…", "Delete": "Deleting…", "Close": "Closing…"}[
            sources.verb(action, self.record(e))], DIM)
        self.hand_over(action, e, panes=panes)

    def create(self, tool: str) -> None:
        """A new agent in a new tab of the workspace and folder you came from."""
        pane, folder = self.origin()
        if not shutil.which(tool):
            self.note = (f"`{tool}` isn't installed.", RED)
            return
        label = panel.tab_label(tool, tool, panel.icons())
        made = herdr.rpc("tab.create", workspace_id=pane.get("workspace_id"), cwd=folder, label=label, focus=False)
        new = made["root_pane"]["pane_id"]
        herdr.set_tokens(new, {"bg_label": label})  # the tab takes the session's name later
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
                self.older = rest[0]
                self.load()
                continue
            do, e, note, error, child = rest
            try:
                child.stdin.write("seen\n")  # else it raises an alert about a failure
                child.stdin.close()
            except OSError:
                pass
            if do == "reply":
                self.sending -= 1
                if error:
                    self.handled.discard(e["key"] + e["mark"])
                    self.note = (f"Not sent to “{clip(e['title'], 24)}”: {error} "
                                 "Your text is kept: r tries again.", RED)
                else:
                    self.note = (f"Sent to “{clip(e['title'], 40)}”.", GREEN)
            elif error:
                self.note = (f"Couldn't {do} “{clip(e['title'], 24)}”: {error}", RED)
            else:
                self.note = (note, GREEN)
                self.removed.add(e["key"])
                self.move_on(e)

    # -------------------------------------------------------------- screen

    def screen(self, w: int, h: int) -> tuple[list[str], tuple[int, int] | None, list[tuple[int, int, str]]]:
        e, inner = self.subject(), w - 2
        foot, cursor = self.footer(inner)
        foot = foot[-max(1, h - 1):]
        room = h - len(foot)
        self.spots = {}
        if self.ask and self.ask[0] == "help":
            body = [paint(line, DIM) for line in HELP.split("\n")]
        else:
            below = min(16, room * 2 // 5)
            body = self.list_rows(inner, room - below)
            body += [""] * (room - below - len(body))
            if below > 2:
                body += [paint("─" * inner, DIM)] + self.details(e, inner, below - 1)
        body = body[:room] + [""] * (room - len(body))
        if cursor:
            cursor = cursor[0] + room, cursor[1] + 1
        return [" " + line for line in body + foot], cursor, self.menu_box(w, h)

    def menu_box(self, w: int, h: int) -> list[tuple[int, int, str]]:
        if not self.ask or self.ask[0] != "menu":
            return []
        _, e, at, (row, col) = self.ask
        items, wide = self.menu(e), 18
        row, col = max(0, min(row, h - len(items) - 2)), max(0, min(col, w - wide))
        self.box = row, col, len(items) + 2, wide
        out = [(row, col, "┌" + "─" * (wide - 2) + "┐")]
        for n, (key, label) in enumerate(items):
            text = f" {pad(label, 8)}{ {' ': 'space'}.get(key, key):>6} "
            out.append((row + n + 1, col, "│" + paint(text, *([REVERSE] if n == at else [RED] if key in "xd" else []))
                        + "│"))
        return out + [(row + len(items) + 1, col, "└" + "─" * (wide - 2) + "┘")]

    def details(self, e: dict | None, w: int, h: int) -> list[str]:
        if not e:
            return self.where(self.picked, "", w)[:h] if self.picked else []
        right = f"{panel.icons().get(e['tool'], '•')} {e['tool']}"
        use = self.usage(e) if w >= 80 else ""
        right += f" · {use}" if use else ""
        right += f" · {age(e['updated'])}" if e["updated"] and e["state"] != "working" else ""
        title = f"{panel.status_icon(e)} {panel.display_title(e)}"
        out = [paint(pad(title, w - width(right) - 1), *session_style(e, title=True)) + " " + paint(right, DIM)]
        was = f" · was “{e['native']}”" if e["title"] != e["native"] else ""
        out += self.where(e["cwd"], was, w)
        left = h - len(out) - 1
        if e["note"]:
            lines = wrap(e["note"], w - 2)[:max(1, min(3, left))]
            out += [paint("  " + line, BOLD if panel.phase(e["state"]) == "needs" else "0") for line in lines]
        if e["session"] and e["state"] != "working":
            text = self.message(e)
            if text and text != e["note"]:
                room = h - len(out)
                lines = wrap(re.sub(r"\n\s*\n", "\n", text), w - 2)
                if len(lines) > room > 0:
                    lines = lines[:room - 1] + ["… enter opens it"]
                out += [paint("  " + line, DIM) for line in lines[:max(0, room)]]
        return out[:h]

    def list_rows(self, w: int, h: int) -> list[str]:
        """The tree, and in `spots` which row is on which line."""
        hidden, logos, folded = store.load("hidden"), panel.icons(), self.folded()
        what = f"All · {len(self.entries)}" if self.all else f"Active · {len(self.entries)}"
        more = "a shows the active ones" if self.all else "a shows all"
        query = clip(f"   / {self.find}", w - width(what)) if self.find else ""
        hint = f"   {more}" if width(what + query + "   " + more) <= w else ""
        out = [paint(what, BOLD) + paint(query, BLUE) + paint(hint, DIM)]
        out += [paint(clip(f"Can't read {tool} sessions: {err}", w), RED) for tool, err in self.errors.items()]
        if not self.rows:
            text = "Loading…" if not self.loaded else "Nothing matches." if self.find else \
                "No sessions. n starts one." if self.all or not self.total else "Nothing is active. a shows all."
            return out + [paint(text, DIM)]
        heads, lines = panel.headings(self.entries, logos), []
        for key, e in self.rows:
            chosen = [REVERSE] if key == self.picked else []
            if not e:
                text = heads[key]
                if key in folded:
                    states = [x["state"] for x in self.entries if panel.project(x["cwd"]) == key]
                    text = "▸" + text[1:] + "  " + "  ".join(
                        f"{panel.ICON[s]} {states.count(s)}" for s in panel.RANK if s in states)
                lines.append(paint(pad(text, w), BOLD, BLUE, *chosen))
                continue
            flags = "hidden" if panel.is_hidden(hidden, e) else "elsewhere" \
                if e["session"] and not e["session"]["background"] and not e["pane"] else ""
            use = self.usage(e) if e["state"] == "working" and w >= 80 else ""
            old = age(e["updated"]) if e["updated"] and not use else ""  # one time per row is enough
            tail = f"{pad(flags, 9)} {logos.get(e['tool'], '•')} {pad(e['tool'], 6)} "
            tail = f"{use}  {tail}" if use else tail
            # Leave room for the number, status, star and name before adding the folder.
            if not self.grouped() and w - width(tail) >= 36:
                tail += pad(os.path.basename(e["cwd"].rstrip("/")), 18) + " "
            tail += f"{old:>4}"
            number = e.get("number", 10)
            name = ("  " if self.grouped() else "") + (f"{number} " if number < 10 else "  ") + \
                f"{panel.status_icon(e)} {panel.display_title(e)}"
            if e["note"] and w > 100:
                name = pad(name, (w - width(tail)) // 2) + "  " + e["note"]
            line = pad(name, w - width(tail) - 1) + " " + tail
            lines.append(paint(line, *session_style(e), *chosen))
        room = max(1, h - len(out))
        if self.follow and self.picked in (keys := [key for key, _ in self.rows]):
            at = keys.index(self.picked)
            self.top = max(at - room + 1, min(self.top, at))
        self.top = max(0, min(self.top, len(lines) - room))
        shown = lines[self.top:self.top + room]
        self.spots = {len(out) + n: self.rows[self.top + n][0] for n in range(len(shown))}
        return out + shown

    def footer(self, w: int) -> tuple[list[str], tuple[int, int] | None]:
        kind = self.ask[0] if self.ask else None
        if kind == "line":
            _, purpose, e, line = self.ask
            label = {"reply": "Reply: ", "alias": "Rename in herdr: ", "find": "Search: "}[purpose]
            tip = {"reply": "enter sends it · esc keeps it as a draft",
                   "alias": "enter saves · empty goes back to the original name · esc cancels",
                   "find": "enter keeps the filter · esc clears it"}[purpose]
            lines, (row, col) = line.show(w - width(label), 4)
            shown = [(paint(label, BOLD, BLUE) if n == 0 else " " * width(label)) + clean(text)
                     for n, text in enumerate(lines)]
            return [*shown, paint(clip(tip, w), DIM)], (row, col + width(label))
        if kind == "confirm":
            _, action, e, panes = self.ask
            text = sources.question(action, self.record(e), e["title"], e["state"], self.places(panes))
            return [paint(line, BOLD, RED) for line in wrap(text, w)], None
        if kind == "new":
            logos, folder = panel.icons(), self.origin()[1]
            kinds = "   ".join(f"{n} {logos[t]} {name}" for n, (t, name) in enumerate(NEW, 1))
            return [paint(clip(f"New session in {short_dir(folder, 50)}", w), BOLD),
                    paint(clip(f"{kinds}   esc back", w), BLUE)], None
        if kind == "help":
            return [paint("any key goes back", DIM)], None
        note, color = self.note
        if self.sending and not note:
            note, color = "Sending…", DIM
        return [paint(line, color) for line in wrap(note, w)[:3] if note] + hints(w), None

    # -------------------------------------------------------------- loop

    def run(self) -> None:
        signal.signal(signal.SIGHUP, lambda *_: sys.exit())  # closed with the mouse: still clean up
        with Terminal() as t:
            try:
                while not self.close:
                    self.load()
                    if self.picked not in [key for key, _ in self.rows] and self.rows and not self.ask:
                        self.pick_first()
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


def main() -> None:
    Card(os.environ.get("ARGUS_PANE", "")).run()
