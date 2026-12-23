"""One private, in-memory inbox for the currently registered secretary."""
from __future__ import annotations

import hashlib
import time

from context import herdr, is_secretary, last_turns, logfile, native, transcript, visible

INTRO = "You are the registered Athena secretary."
PING = "[Athena] New events. Review your inbox per the athena skill. Prefer the Athena MCP tool."
REST = {"done", "idle"}


def key(p):
    return (p["agent"].removesuffix("-bg"), native(p) or p["terminal_id"])


class Watcher:
    def __init__(self, owner, wake, launching=False):
        self.owner = owner["terminal_id"]
        self.pane = owner["pane_id"]
        self.secretary = None if launching else key(owner)
        self.wake = wake
        self.rows, self.pending, self.cursors = {}, {}, {}
        self.paths, self.stamps, self.since = {}, {}, {}
        self.seq, self.notified, self.last_ping = 0, 0, 0
        self.waiting_for_inbox = launching
        self.mirrors = set()
        self.stopped = False
        self.error = None

    def refresh(self, snap):
        now = time.time()
        owner = next((p for p in snap["panes"] if p["terminal_id"] == self.owner), None)
        if not owner or (self.secretary and not owner.get("agent")):
            self.stopped = True
            return
        self.pane = owner["pane_id"]
        if owner.get("agent"):
            current = key(owner)
            if self.secretary and current != self.secretary and self.secretary != (current[0], self.owner):
                self.stopped = True
                return
            self.secretary = current

        # Prefer an interactive pane over an Argus placeholder of the same session.
        chosen = {}
        for p in snap["panes"]:
            if not p.get("agent") or p is owner or key(p) == self.secretary:
                continue
            if key(p) not in chosen or not p["agent"].endswith("-bg"):
                chosen[key(p)] = p

        rows = {}
        for k, p in chosen.items():
            tool, _ = k
            sid = native(p)
            status = p["agent_status"]
            row = {"pane": p["pane_id"], "agent": tool, "session": sid or None,
                   "status": status, "title": p.get("terminal_title_stripped") or p.get("label") or "",
                   "cwd": p.get("foreground_cwd") or p.get("cwd")}
            if sid and (k not in self.paths or (not self.paths[k] and int(now) % 30 < 2)):
                self.paths[k] = logfile(tool, sid)
            path = self.paths.get(k)
            stamp = None
            if path:
                try:
                    stat = path.stat()
                    stamp = (stat.st_ino, stat.st_size)
                except OSError:
                    self.paths[k] = None
            # Argus can show our thread separately when the actual pane has no native ID.
            if stamp and k not in self.mirrors and (not self.stamps.get(k) or (stamp != self.stamps[k] and self.stamps[k][1] < 524288)):
                try:
                    if is_secretary(path, tool, INTRO):
                        self.mirrors.add(k)
                except OSError:
                    pass
            if k in self.mirrors:
                continue
            row["source"] = "native" if stamp else "visible"
            rows[k] = row
            previous = self.rows.get(k, {}).get("status")
            changed = stamp and stamp != self.stamps.get(k) and previous is not None
            self.stamps[k] = stamp
            event = None
            if status != previous and not (previous in REST and status in REST):
                self.since[k] = now
                self.pending.pop(k, None)
            if status == "blocked" and (previous != status or changed):
                event = "blocked"
            elif status in REST and (previous not in REST or changed):
                event = "review"
            elif status == "working" and now - self.since[k] >= 1800:
                event = "long_running"
                self.since[k] = now
            if event:
                self.seq += 1
                self.pending[k] = {"id": self.seq, "event": event, "time": int(now)}
        for k in self.rows.keys() - rows.keys():
            for mapping in (self.paths, self.pending, self.stamps, self.since):
                mapping.pop(k, None)
            for cursor in list(self.cursors):
                if cursor[0] == k:
                    del self.cursors[cursor]
        self.rows = rows

    def notify(self, snap):
        # No source text in an automated prompt. Never target another worker.
        events = [e for e in self.pending.values() if e["id"] > self.notified]
        now = time.time()
        if not self.wake or self.waiting_for_inbox or not self.secretary or not events or now - self.last_ping < 15:
            return
        if not any(e["event"] == "blocked" or now - e["time"] >= 5 for e in events):
            return
        owner = next((p for p in snap["panes"] if p["terminal_id"] == self.owner), None)
        if (not owner or not owner.get("agent") or key(owner) != self.secretary
                or owner["agent_status"] not in REST or owner["pane_id"] != self.pane
                or owner.get("focused") or snap.get("focused_pane_id") in (None, self.pane)):
            return
        self.last_ping = now
        # A transport timeout can follow successful delivery. Never replay an uncertain submission.
        self.notified = self.seq
        self.waiting_for_inbox = True
        try:
            herdr.rpc("agent.prompt", target=self.pane, text=PING)
            self.error = None
        except herdr.HerdrError as exc:
            self.error = exc.code
            if exc.code == "agent_blocked":
                self.waiting_for_inbox = False
                self.notified = min(e["id"] for e in events) - 1
        except OSError:
            self.error = "delivery uncertain, inspect inbox"

    def read(self, k, *, turns=5, diff=False, reader="", screen=False):
        row = self.rows[k]
        cursor = (k, reader)
        path = self.paths.get(k)
        out = {"pane": row["pane"], "session": row["session"]}
        if path and not screen:
            try:
                stat = path.stat()
                inode, offset = self.cursors.get(cursor, (None, 0)) if diff else (None, 0)
                if inode != stat.st_ino or offset > stat.st_size:
                    offset = 0
                items, end = transcript(path, k[0], offset)
                if items or (diff and offset):
                    if diff:
                        self.cursors[cursor] = (stat.st_ino, end)
                    return dict(out, source="native", messages=last_turns(items, turns) if turns else items)
            except OSError:
                pass
        text = visible(row["pane"])
        stamp = hashlib.sha256(text.encode()).hexdigest()
        same = diff and self.cursors.get(cursor) == (stamp, 0)
        if diff:
            self.cursors[cursor] = (stamp, 0)
        return dict(out, source="visible", messages=[] if same else [{"role": "screen", "text": text}])

    def query(self, req):
        cmd = req["cmd"]
        if cmd == "status":
            return {"secretary": self.pane, "wake": self.wake, "pending": len(self.pending),
                    "waiting_for_inbox": self.waiting_for_inbox, "last_error": self.error}
        if cmd == "stop":
            self.stopped = True
            return {"stopped": True}
        if cmd == "list":
            return list(self.rows.values())
        if cmd == "inbox":
            self.waiting_for_inbox = False
            self.notified = self.seq
            return sorted([dict(e, **self.rows[k]) for k, e in self.pending.items()],
                          key=lambda e: (e["event"] != "blocked", e["id"]))
        if cmd == "ack":
            ids = set(req["ids"])
            done = []
            for k, event in list(self.pending.items()):
                if event["id"] in ids:
                    done.append(self.pending.pop(k)["id"])
            return {"acked": sorted(done), "stale": sorted(ids - set(done))}
        if cmd == "search":
            term = req["term"].casefold()
            if not term:
                raise ValueError("empty query")
            hits, errors = [], []
            for k, row in self.rows.items():
                try:
                    data = self.read(k, turns=None)
                except (OSError, herdr.HerdrError):
                    errors.append(row["pane"])
                    continue
                for item in reversed(data["messages"]):
                    i = item["text"].casefold().find(term)
                    if i >= 0:
                        hits.append(dict(item, text=item["text"][max(0, i-100):i+200], pane=row["pane"]))
                    if len(hits) == 50:
                        return {"hits": hits, "unavailable": errors, "limited": True}
            return {"hits": hits, "unavailable": errors, "limited": False}
        hits = [k for k, r in self.rows.items() if req["id"] in (r["pane"], r["session"])]
        if len(hits) != 1:
            raise ValueError("unknown or ambiguous session, check athena list")
        k = hits[0]
        if cmd == "get":
            return self.rows[k]
        if cmd == "diff":
            return self.read(k, turns=None, diff=True, reader=req["reader"])
        if cmd == "read":
            return self.read(k, turns=req["turns"], screen=req["screen"])
        raise ValueError("unknown command")
