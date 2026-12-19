#!/usr/bin/env python3
"""Argus, a herdr plugin: Claude Code and Codex background sessions in the bottom-left agent panel.

argus.py open               the list of agents, in a popup
argus.py toggle-tree        switch the panel between tree and flat
argus.py watch [--detach]   keep the panel up to date; one per herdr server
argus.py list [--all]       print sessions as JSON
argus.py card, work         used by the plugin itself
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys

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


def open_card() -> None:
    """The list of agents, over the main area. It leaves the sidebar in view."""
    start_watcher()
    snap = herdr.snapshot()
    context = json.loads(os.environ.get("HERDR_PLUGIN_CONTEXT_JSON") or "{}")
    here = context.get("focused_pane_id") or snap.get("focused_pane_id") or ""
    area = next((x["area"] for x in snap["layouts"] if x["tab_id"] == snap.get("focused_tab_id")),
                {"width": 100, "height": 30})
    herdr.rpc("plugin.pane.open", plugin_id=herdr.PLUGIN, entrypoint="card", placement="popup",
              width=area["width"] - 4, height=area["height"] - 2, focus=True, env={"ARGUS_PANE": here})


def work() -> None:
    """Do the job on stdin: reply, archive or delete.

    It's a process of its own because the list can close at any moment, for one when the tab
    that you were in goes away with its session.
    """
    import sources
    job = json.loads(sys.stdin.readline())
    do, key, title = job["do"], job["key"], job["title"]
    note = error = None
    if do == "reply":
        store.set_draft(key, job["text"])  # kept until it has arrived
    try:
        if do == "reply":
            sources.reply(job["session"], job["text"], job["pane"])
            store.set_draft(key, "")
        else:
            note = panel.remove(do, job["session"], job["panes"])
    except Exception as e:
        error = str(e) or type(e).__name__
    try:
        print(json.dumps({"note": note, "error": error}), flush=True)
        seen = sys.stdin.readline()
    except BrokenPipeError:
        seen = ""
    if error and not seen:  # the list closed before it could show this
        what = "Not sent to" if do == "reply" else f"Couldn't {do}"
        tip = " Your text is kept: press r on it to try again." if do == "reply" else ""
        herdr.rpc("notification.show", title=f"{what} {title}", sound="request", body=error + tip)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("open")
    sp.add_parser("toggle-tree")
    sp.add_parser("watch").add_argument("--detach", action="store_true")
    sp.add_parser("list").add_argument("--all", action="store_true")
    sp.add_parser("card")
    sp.add_parser("work")
    a = ap.parse_args()
    if a.cmd == "open":
        open_card()
    elif a.cmd == "toggle-tree":
        with store.edit("options") as options:
            options["flat"] = not options.get("flat")
        start_watcher()
    elif a.cmd == "watch":
        start_watcher() if a.detach else watch()
    elif a.cmd == "work":
        work()
    elif a.cmd == "card":
        import card
        card.main()
    else:
        import sources
        found, errors = sources.collect(a.all)
        print(json.dumps({"sessions": found, "errors": errors}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
