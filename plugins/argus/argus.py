#!/usr/bin/env python3
"""Argus, a herdr plugin: Claude Code and Codex background sessions in the bottom-left agent panel.

argus.py open               turn on the panel's keys (a small key bar pops up)
argus.py open --all         the full list, with hidden and older sessions
argus.py toggle-tree        switch the panel between tree and flat
argus.py watch [--detach]   keep the panel up to date; one per herdr server
argus.py list [--all]       print sessions as JSON
argus.py card, reply        used by the plugin itself
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time

import herdr
import panel
import store


def start_watcher() -> None:
    null = subprocess.DEVNULL
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "watch"], start_new_session=True,
                     stdin=null, stdout=null, stderr=null)


def watch() -> None:
    os.closerange(3, 64)  # after restarting itself: the lock from before, which would keep us out
    lock = open(panel.server_file("watch").with_suffix(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return  # one watcher per herdr server
    os.set_inheritable(lock.fileno(), True)  # keep the lock when the watcher restarts itself
    panel.Watcher().run()


def open_card(full: bool) -> None:
    """The key bar, or the full list, over the main area. Never covers the sidebar."""
    start_watcher()
    snap = herdr.snapshot()
    context = json.loads(os.environ.get("HERDR_PLUGIN_CONTEXT_JSON") or "{}")
    here = os.environ.get("ARGUS_PANE") or context.get("focused_pane_id") or snap.get("focused_pane_id") or ""
    area = next((x["area"] for x in snap["layouts"] if x["tab_id"] == snap.get("focused_tab_id")),
                {"width": 100, "height": 30})
    width, height = (130, area["height"] - 4) if full else (100, 13)
    for _ in range(20):
        try:
            herdr.rpc("plugin.pane.open", plugin_id=herdr.PLUGIN, entrypoint="card", placement="popup",
                      width=min(width, area["width"] - 2), height=min(height, area["height"]), focus=True,
                      env={"ARGUS_MODE": "list" if full else "bar", "ARGUS_PANE": here})
            return
        except herdr.HerdrError as e:
            if e.code != "ui_busy" or not full:
                raise
            time.sleep(0.1)  # the key bar that asked for the list is still closing


def reply() -> None:
    """Deliver the reply on stdin. A process of its own, so closing the key bar can't cut it off."""
    import sources
    job = json.loads(sys.stdin.readline())
    key, title = job["key"], job["title"]
    store.set_draft(key, job["text"])  # kept until it has arrived
    try:
        sources.reply(job["session"], job["text"], job["pane"])
        store.set_draft(key, "")
        error = None
    except Exception as e:
        error = str(e) or type(e).__name__
    try:
        print(json.dumps({"error": error}), flush=True)
        seen = sys.stdin.readline()
    except BrokenPipeError:
        seen = ""
    if error and not seen:  # the key bar closed before it could show this
        herdr.rpc("notification.show", title=f"Not sent to {title}", sound="request",
                  body=f"{error} Your text is kept: press r on it to try again.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("open").add_argument("--all", action="store_true")
    sp.add_parser("toggle-tree")
    sp.add_parser("watch").add_argument("--detach", action="store_true")
    sp.add_parser("list").add_argument("--all", action="store_true")
    sp.add_parser("card")
    sp.add_parser("reply")
    a = ap.parse_args()
    if a.cmd == "open":
        open_card(a.all)
    elif a.cmd == "toggle-tree":
        with store.edit("options") as options:
            options["flat"] = not options.get("flat")
        start_watcher()
    elif a.cmd == "watch":
        start_watcher() if a.detach else watch()
    elif a.cmd == "reply":
        reply()
    elif a.cmd == "card":
        import card
        card.main()
    else:
        import sources
        found, errors = sources.collect(a.all)
        print(json.dumps({"sessions": found, "errors": errors}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
