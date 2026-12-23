"""All fixtures are local and synthetic."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import athena
import context
from watcher import INTRO, Watcher, PING

ME = {"terminal_id": "t1", "pane_id": "w1:p1", "agent": "codex", "agent_status": "idle",
      "agent_session": {"value": "owner"}}
WORK = dict(ME, terminal_id="t2", pane_id="w2:p1", agent_status="working", agent_session={"value": "abc"})


def snap(*panes, owner=ME):
    return {"panes": [owner, *panes], "focused_pane_id": "w2:p1"}


def entry(role, text):
    return json.dumps({"type": "response_item", "payload": {"type": "message", "role": role,
                       "content": [{"type": "text", "text": text}]}}) + "\n"


class TestAthena(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        for name in ("CLAUDE_HOME", "CODEX_HOME"):
            p = patch.object(context, name, self.root)
            p.start()
            self.addCleanup(p.stop)
        self.path = self.root / "sessions/2026/01/01/rollout-date-abc.jsonl"
        self.path.parent.mkdir(parents=True)
        self.w = Watcher(ME, True)

    def test_review_once_and_stale_ack(self):
        self.w.refresh(snap(WORK))
        self.assertFalse(self.w.pending)
        for status in ("done", "idle", "idle"):
            self.w.refresh(snap(dict(WORK, agent_status=status)))
        self.assertEqual(self.w.seq, 1)
        self.w.refresh(snap(dict(WORK, agent_status="blocked")))
        self.assertEqual(self.w.query({"cmd": "ack", "ids": [1]})["stale"], [1])
        self.assertEqual(self.w.query({"cmd": "inbox"})[0]["event"], "blocked")
        self.w.query({"cmd": "ack", "ids": [2]})
        self.w.refresh(snap(dict(WORK, agent_status="blocked")))
        self.assertFalse(self.w.pending)

    @patch("watcher.herdr.rpc")
    def test_wake_only_bound_idle_secretary(self, rpc):
        blocked = dict(WORK, agent_status="blocked")
        self.w.refresh(snap(blocked))
        for owner in (dict(ME, focused=True), dict(ME, agent_status="working"), dict(ME, agent_status="blocked"),
                      dict(ME, agent_session={"value": "different"})):
            self.w.notify(snap(blocked, owner=owner))
        rpc.assert_not_called()
        self.w.notify(snap(blocked))
        self.w.last_ping = 0
        self.w.notify(snap(blocked))
        rpc.assert_called_once_with("agent.prompt", target="w1:p1", text=PING)
        self.w.refresh(snap(blocked, owner=dict(ME, agent_session={"value": "different"})))
        self.assertTrue(self.w.stopped)

    def test_turns_diff_rotation_and_search(self):
        self.path.write_text(entry("developer", "private") + entry("user", "first") + entry("assistant", "ok")
                             + entry("user", "second") + entry("assistant", "which?") + '{"partial":')
        self.w.refresh(snap(WORK))
        k = ("codex", "abc")
        self.assertEqual(len(self.w.read(k, turns=1)["messages"]), 2)
        self.assertEqual(len(self.w.read(k, turns=None, diff=True)["messages"]), 4)
        self.assertFalse(self.w.read(k, diff=True)["messages"])
        self.assertEqual(self.w.query({"cmd": "search", "term": "WHICH"})["hits"][0]["pane"], "w2:p1")
        with self.path.open("a") as f:
            f.write('1}\n' + entry("user", "third"))
        self.assertEqual(self.w.read(k, diff=True)["messages"][0]["text"], "third")
        self.path.write_text(entry("user", "replaced"))
        self.assertEqual(self.w.read(k, diff=True)["messages"][0]["text"], "replaced")

    def test_claude_filters_and_missing_identity(self):
        d = self.root / "projects/p"
        d.mkdir(parents=True)
        items = [{"type": "thinking", "thinking": "private"}, {"type": "tool_use", "input": "secret"},
                 {"type": "text", "text": "ready"}]
        (d / "abc.jsonl").write_text(json.dumps({"type": "assistant", "message": {
            "role": "assistant", "content": items}}) + "\n")
        self.w.refresh(snap(dict(WORK, agent="claude")))
        result = self.w.read(("claude", "abc"))
        self.assertEqual([x["text"] for x in result["messages"]], ["ready"])
        self.w.refresh(snap(dict(WORK, agent_session={"value": "../abc"})))
        with patch("context.herdr.rpc", return_value={"read": {"text": "dialog"}}) as rpc:
            self.assertEqual(self.w.read(("codex", "t2"))["source"], "visible")
            rpc.assert_called_once_with("agent.read", target="w2:p1", source="visible")

    def test_dedup_exit_and_self(self):
        bg = dict(WORK, agent="codex-bg", pane_id="w3:p1", terminal_id="t3", tokens={"bg_sid": "abc"})
        duplicate = dict(ME, pane_id="w4:p1", terminal_id="t4")
        self.w.refresh(snap(bg, WORK, duplicate))
        self.assertEqual([r["pane"] for r in self.w.rows.values()], ["w2:p1"])
        self.w.refresh(snap())
        self.assertFalse(self.w.rows)

    def test_argus_mirror_without_owner_ref(self):
        me = dict(ME, agent_session=None)
        w = Watcher(me, True)
        self.path.write_text(entry("assistant", INTRO))
        worker = dict(WORK, agent="codex-bg", agent_status="done")
        w.refresh(snap(worker, owner=me))
        self.assertTrue(w.pending)
        with self.path.open("a") as f:
            f.write(entry("user", INTRO + " Read the skill."))
        w.refresh(snap(worker, owner=me))
        self.assertFalse(w.rows)
        self.assertFalse(w.pending)

    @patch("watcher.herdr.rpc")
    def test_failed_inbox_cannot_cause_repeated_wakes(self, rpc):
        self.w = Watcher(ME, True, launching=True)
        blocked = snap(dict(WORK, agent_status="blocked"))
        self.w.refresh(blocked)
        self.w.notify(blocked)
        rpc.assert_not_called()
        self.w.query({"cmd": "inbox"})
        for _ in range(3):
            self.w.refresh(snap(WORK))
            self.w.refresh(blocked)
            self.w.last_ping = 0
            self.w.notify(blocked)
        rpc.assert_called_once()
        self.assertTrue(self.w.query({"cmd": "inbox"}))
        self.assertTrue(self.w.pending)

    @patch("athena.request")
    def test_mcp_scope(self, request):
        for cmd in ("stop", "start", "send", "_watch"):
            self.assertTrue(athena.mcp_call({"name": "athena", "arguments": {"action": cmd}})["isError"])
        request.assert_not_called()
        request.return_value = []
        athena.mcp_call({"name": "athena", "arguments": {"action": "inbox", "cmd": "stop"}})
        request.assert_called_once_with({"cmd": "inbox"})

    def test_cli_fake_server(self):
        import threading
        active = ME
        # Real socket protocol, isolated HOME and a fake Herdr peer.
        address = str(self.root / "herdr.sock")
        env = dict(os.environ, HOME=str(self.root), HERDR_SOCKET_PATH=address, HERDR_ENV="1",
                   HERDR_PANE_ID="w1:p1", CODEX_HOME=str(self.root), CLAUDE_CONFIG_DIR=str(self.root))
        def cli(*args):
            return json.loads(subprocess.check_output([sys.executable, str(athena.HERE), *args],
                                                      text=True, env=env, timeout=8))
        with socket.socket(socket.AF_UNIX) as peer:
            peer.bind(address)
            peer.listen()
            peer.settimeout(.2)
            stop = threading.Event()
            def respond():
                while not stop.is_set():
                    try:
                        conn, _ = peer.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        data = json.loads(conn.makefile("rb").readline())
                        result = {"snapshot": snap(dict(WORK, agent_status="blocked"), owner=active)}
                        if data["method"] == "agent.read":
                            result = {"read": {"text": "allow?"}}
                        conn.sendall(json.dumps({"result": result}).encode() + b"\n")
            thread = threading.Thread(target=respond, daemon=True)
            thread.start()
            try:
                self.assertFalse(cli("register")["wake"])
                env.pop("HERDR_ENV")
                env.pop("HERDR_SOCKET_PATH")
                self.assertEqual(cli("list")[0]["pane"], "w2:p1")
                self.assertEqual(cli("inbox", "--json")[0]["event"], "blocked")
                self.assertEqual(cli("read", "w2:p1")["messages"][0]["text"], "allow?")
                calls = [{"method": "initialize"}, {"method": "tools/list"},
                         {"method": "tools/call", "params": {"name": "athena", "arguments": {"action": "inbox"}}}]
                body = "".join(json.dumps(dict(item, id=i, jsonrpc="2.0")) + "\n" for i, item in enumerate(calls))
                result = subprocess.check_output([sys.executable, str(athena.HERE), "_mcp"],
                                                 input=body, text=True, env=env, timeout=8)
                answers = [json.loads(x)["result"] for x in result.splitlines()]
                self.assertEqual(answers[1]["tools"][0]["name"], "athena")
                self.assertEqual(json.loads(answers[2]["content"][0]["text"])[0]["event"], "blocked")
                self.assertEqual(cli("ack", "1")["acked"], [1])
                self.assertEqual(cli("inbox"), [])
                self.assertTrue(cli("stop")["stopped"])
                # Mimic a fresh shell launching the secretary, with no real agent binary.
                active = dict(ME, agent=None, agent_session=None)
                env.update(HERDR_ENV="1", HERDR_SOCKET_PATH=address, PATH=str(self.root))
                fake = self.root / "codex"
                fake.write_text(f'#!/bin/sh\n"{sys.executable}" "{athena.HERE}" status\n')
                fake.chmod(0o700)
                self.assertTrue(cli("start", "--wake")["wake"])
                for _ in range(30):
                    if not (self.root / ".local/state/herdr/plugins/local.athena/inbox.sock").exists():
                        break
                    time.sleep(.05)
                self.assertFalse((self.root / ".local/state/herdr/plugins/local.athena/inbox.sock").exists())
            finally:
                stop.set()
                thread.join(1)
