#!/usr/bin/env python3
"""A background session's place in herdr: a light card that becomes the live session once focused.

An attached client takes 100 MB or more, so it only starts when you look. Leaving it (ctrl+z)
brings the card back; the session keeps running either way.
"""
from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import termios
import time
import traceback
import tty

import herdr
import store
from sources import open_argv, session_key
from text import clip

PANE = os.environ.get("HERDR_PANE_ID", "")
# Whatever the client left switched on: alternate screen, mouse, paste, focus, keyboard modes.
# Its title goes too, because the panel tells by the title which session a tab shows.
RESET = ("\x1b]0;\x07\x1b[?1049l\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[?1004l"
         "\x1b[<u\x1b[0m\x1b[?25h\x1b[2J\x1b[H")
GLANCE_S = 0.2  # passing through with next/previous shouldn't attach every session on the way


def write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def mark_live(live: bool) -> None:
    """Tells the watcher that you have this session open, so it leaves the tab alone."""
    try:
        herdr.set_tokens(PANE, {"bg_live": "1" if live else None})
    except (OSError, RuntimeError, ValueError):
        pass


def wait_for_you(fd: int, must_leave_first: bool) -> None:
    """Return once this pane is focused, or Enter is pressed."""
    armed, focused_at = not must_leave_first, None
    while True:
        wait = None if focused_at is None else max(0.0, focused_at + GLANCE_S - time.time())
        if not select.select([fd], [], [], wait)[0]:
            return  # still focused
        data = os.read(fd, 4096)
        if not data:
            sys.exit()  # the pane is gone
        if b"\r" in data or b"\n" in data:
            return
        if data.rfind(b"\x1b[O") > data.rfind(b"\x1b[I"):
            armed, focused_at = True, None
        elif b"\x1b[I" in data and armed:
            focused_at = time.time()


def main() -> None:
    s = json.loads(os.environ.pop("ARGUS_SESSION"))
    open_now = bool(os.environ.pop("ARGUS_OPEN", ""))
    fd = sys.stdin.fileno()
    cooked = termios.tcgetattr(fd)
    signal.signal(signal.SIGINT, lambda *_: None)  # ctrl+c belongs to the session; exec resets this
    note, left = "Opens when you come here.", False
    while True:
        title = clip(store.load("aliases").get(session_key(s)) or s["name"], 80)
        if not open_now:
            tty.setraw(fd)
            write(f"{RESET}\x1b[?25l\x1b[?1004h\r\n  \x1b[1m{title}\x1b[0m\r\n  \x1b[2m{note}\x1b[0m")
            wait_for_you(fd, left)
            termios.tcsetattr(fd, termios.TCSADRAIN, cooked)
        open_now = False
        write(f"{RESET}  Opening {title}…")
        mark_live(True)
        code = subprocess.call(open_argv(s))
        mark_live(False)
        note = "Still running in the background. Enter opens it again."
        if code:
            note = f"`{' '.join(open_argv(s))}` failed (exit {code}). Enter tries again."
        left = True


if __name__ == "__main__":
    try:
        main()
    except Exception:  # without this the tab would vanish, which reads as you closing it
        store.STATE.mkdir(parents=True, exist_ok=True)
        (store.STATE / "session-error.txt").write_text(traceback.format_exc())
        write(f"{RESET}This tab hit a problem; details are in {store.STATE}/session-error.txt\r\n")
        time.sleep(3600)
