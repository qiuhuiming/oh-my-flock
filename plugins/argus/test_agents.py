"""Offline tests: python3 -m unittest"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import card
import panel
import repo
import sources
import store
import text
import usage
from panel import build, headings, mark, pane_sessions, rows, wanted

NOW = 1_800_000_000.0


def session(id, name="", cwd="/code/app", state="idle", tool="claude", **k):
    return {"tool": tool, "id": id, "short": id[:8], "background": True, "name": name or id, "cwd": cwd,
            "state": state, "menu": None, "note": "", "updated": NOW, "ended": "", "started": NOW - 100,
            "pid": None, "busy": state == "working", "parent": None} | k


def pane(id, agent="claude", title="", focused=False, cwd="/code/app", status="idle", **tokens):
    return {"pane_id": id, "workspace_id": id.split(":")[0], "tab_id": id.replace("p", "t"), "agent": agent,
            "terminal_id": "term" + id, "terminal_title_stripped": title, "focused": focused, "cwd": cwd,
            "agent_status": status, "tokens": tokens}


def snapshot(*panes):
    return {"panes": list(panes),
            "workspaces": [{"workspace_id": w, "number": int(w[1:]), "label": w}
                           for w in sorted({p["workspace_id"] for p in panes})],
            "tabs": [{"tab_id": p["tab_id"], "workspace_id": p["workspace_id"],
                      "number": int(p["tab_id"].split(":t")[1]), "label": "1", "pane_count": 1} for p in panes]}


def shown(*panes, sessions=(), hidden=None, names=None, tree=True, running=None):
    entries, leave_out, _ = build(snapshot(*panes), list(sessions), running or {}, names or {}, hidden or {}, tree)
    return entries, leave_out


class Duplicates(unittest.TestCase):
    def test_session_in_two_panes_is_listed_once(self):
        a = session("a", "Fix login")
        mine, other = pane("w1:p1", title="Fix login"), pane("w2:p1", title="Fix login")
        entries, out = shown(mine, other, sessions=[a])
        self.assertEqual(([e["pane"] for e in entries], out), (["w1:p1"], ["w2:p1"]))
        entries, out = shown(mine, other | {"focused": True}, sessions=[a])
        self.assertEqual(([e["pane"] for e in entries], out), (["w2:p1"], ["w1:p1"]))

    def test_your_own_pane_beats_the_placeholder(self):
        entries, out = shown(pane("w1:p1", bg_sid="a"), pane("w1:p2", title="Fix login"),
                             sessions=[session("a", "Fix login")])
        self.assertEqual(([e["pane"] for e in entries], out), (["w1:p2"], ["w1:p1"]))

    def test_open_placeholder_beats_a_resting_one(self):
        # A live tab that has been switched to another session, which has a place of its own.
        entries, out = shown(pane("w1:p1", bg_sid="b"), pane("w1:p2", title="B", bg_sid="a", bg_live="1"),
                             sessions=[session("a", "A"), session("b", "B")])
        self.assertEqual(([e["pane"] for e in entries], out), (["w1:p2"], ["w1:p1"]))

    def test_claude_agents_can_switch_without_a_new_hook(self):
        p = pane("w1:p1", title="B") | {"agent_session": {"value": "a"}}
        sessions = [session("a", "A"), session("b", "B")]
        self.assertEqual(pane_sessions([p], sessions, {}), {"w1:p1": "claude:a"})
        proc = {"pid": 12, "argv": ["claude", "agents"]}
        running = {"w1:p1": sources.process_ref(p, [proc], sessions, None)}
        self.assertEqual(pane_sessions([p], sessions, running), {"w1:p1": "claude:b"})

    def test_same_title_is_settled_by_id_then_folder(self):
        a, b = session("a", "X", "/one"), session("b", "X", "/two")
        with_id = pane("w1:p1", title="X", cwd="/one") | {"agent_session": {"value": "b"}}
        by_folder = pane("w1:p2", title="X", cwd="/one")
        unsure = pane("w1:p3", title="X", cwd="/three")
        self.assertEqual(pane_sessions([with_id, by_folder, unsure], [a, b], {}),
                         {"w1:p1": "claude:b", "w1:p2": "claude:a"})

    def test_codex_title_needs_the_same_folder(self):
        s = session("a", "Update docs", "/code/app", tool="codex")
        yes = pane("w1:p1", "codex", "Update docs | app")
        no = pane("w1:p2", "codex", "Update docs | other", cwd="/code/other")
        self.assertEqual(pane_sessions([yes, no], [s], {}), {"w1:p1": "codex:a"})

    def test_codex_alert_uses_the_raw_marker_only(self):
        p = pane("w1:p1", "codex", "Action Required | Fix | app", status="blocked")
        self.assertEqual(panel.pane_title(p | {"terminal_title": "[ ! ] Action Required | Fix | app"}), "Fix")
        self.assertEqual(panel.pane_title(p), "Action Required | Fix")

    def test_process_can_identify_a_pane_without_a_title(self):
        p, s = pane("w1:p1", title="?"), session("a", "A", pid=3)
        running = {"w1:p1": sources.process_ref(p, [{"name": "claude", "pid": 3}], [s], None)}
        self.assertEqual(pane_sessions([p], [s], running), {"w1:p1": "claude:a"})

    def test_codex_thread_beats_title_and_can_change_in_place(self):
        a = session("root", "Original", tool="codex")
        b = session("fork", "Other", tool="codex", parent="root")
        p = pane("w1:p1", "codex", "Other | app")
        for sid in ("root", "fork", "new"):
            p["agent_session"] = {"agent": "codex", "kind": "id", "value": sid}
            entries, _ = shown(p, sessions=[a, b])
            self.assertEqual(entries[0]["key"], "codex:" + sid)
            self.assertEqual(entries[0]["session"], {"root": a, "fork": b}.get(sid))

    def test_fallback_never_guesses_between_two_same_folder_titles(self):
        a, b = [session(sid, "Same", tool="codex") for sid in ("a", "b")]
        p = pane("w1:p1", "codex", "Same | app") | {"agent_session": {"agent": "claude", "value": "b"}}
        self.assertEqual(pane_sessions([p], [a, b], {}), {})

    def test_compact_keeps_binding_only_for_the_same_client(self):
        proc = {"pid": 2, "argv": ["codex"]}
        p = pane("w1:p1", "codex", "Compacting")
        ref = sources.process_ref(p | {"agent_session": {"value": "a"}}, [proc], [], None)
        same = sources.process_ref(p, [proc], [], ref)
        self.assertEqual(pane_sessions([p], [], {"w1:p1": same}), {"w1:p1": "codex:a"})
        for other, client in ((p, proc | {"pid": 3}), (p | {"terminal_id": "new"}, proc)):
            changed = sources.process_ref(other, [client], [], ref)
            self.assertEqual(pane_sessions([other], [], {"w1:p1": changed}), {})
        child = p | {"agent_session": {"value": "child", "agent_id": "worker"}}
        self.assertEqual(pane_sessions([child], [], {"w1:p1": same}), {"w1:p1": "codex:a"})

    def test_resume_matches_only_its_own_tool(self):
        p = pane("w1:p1", "codex")
        a = session("same")
        b = session("same", tool="codex")
        proc = {"pid": 7, "argv": ["/bin/codex", "resume", "same"]}
        self.assertNotIn("id", sources.process_ref(p, [proc], [a], None))
        ref = sources.process_ref(p, [proc], [a, b], None)
        self.assertEqual(pane_sessions([p], [a, b], {"w1:p1": ref}), {"w1:p1": "codex:same"})

    def test_pi_can_run_under_node(self):
        p = pane("w1:p1", "pi") | {"agent_session": {"value": "p"}}
        proc = {"name": "node", "pid": 2, "argv": ["node", "/opt/homebrew/bin/pi"]}
        ref = sources.process_ref(p, [proc], [], None)
        self.assertEqual(ref["id"], "p")
        proc["argv"][1] = "/other/cli.js"
        self.assertNotIn("id", sources.process_ref(p, [proc], [], ref))

    def test_pi_header_and_id_share_one_row_after_compaction(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "custom.jsonl"
            a = pane("w1:p1", "pi", "First") | {"agent_session": {"kind": "path", "value": str(path)}}
            b = pane("w2:p1", "pi", "Second", focused=True) | {"agent_session": {"kind": "id", "value": "abc"}}
            self.assertEqual(len(shown(a, b)[0]), 2)
            path.write_text('{"type":"session","id":"abc"}\n{"type":"compaction","id":"other"}\n')
            entries, out = shown(a, b)
            self.assertEqual([(e["key"], e["session"], e["pane"]) for e in entries], [("pi:abc", None, "w2:p1")])
            self.assertEqual(out, ["w1:p1"])

    def test_resting_placeholder_ignores_old_client_and_live_one_keeps_alert(self):
        s = session("a", "A", tool="codex", state="working")
        p = pane("w1:p1", "codex-bg", "B | app", bg_sid="a") | {"agent_session": {"value": "b"}}
        self.assertEqual(pane_sessions([p], [s], {}), {"w1:p1": "codex:a"})
        p = pane("w1:p1", "codex", status="blocked", bg_sid="a", bg_live="1")
        self.assertEqual(shown(p, sessions=[s])[0][0]["state"], "blocked")

    def test_pane_with_only_a_shell_left_holds_no_session(self):
        # herdr may still call it "claude" and its title may still name the session.
        quit_, place = pane("w1:p1", title="Fix login", status="unknown"), pane("w1:p2", "claude-bg", bg_sid="a")
        ref = sources.process_ref(quit_, [{"name": "-zsh"}], [], None)
        entries, out = shown(quit_, place, sessions=[session("a", "Fix login")], running={"w1:p1": ref})
        self.assertEqual(([e["pane"] for e in entries], out), (["w1:p2"], ["w1:p1"]))


class Listed(unittest.TestCase):
    def check(self, expected, s, sessions=None, hidden=None):
        self.assertEqual(wanted(s, sessions or [s], hidden or {}, NOW), expected)

    def test_active_always_finished_for_a_day(self):
        old = NOW - 2 * sources.DAY
        self.check(True, session("a", state="blocked", updated=old))
        self.check(True, session("a", state="working", updated=old))
        self.check(True, session("a", state="done", updated=NOW - sources.DAY + 60))
        self.check(False, session("a", state="done", updated=old))
        self.check(False, session("a", state="working", background=False))

    def test_hidden_until_something_changes(self):
        s = session("a", state="done", ended="t1")
        self.check(False, s, hidden={"claude:a": mark(s)})
        self.check(True, s | {"ended": "t2"}, hidden={"claude:a": mark(s)})
        self.check(True, s | {"state": "blocked"}, hidden={"claude:a": mark(s)})

    def test_original_of_a_moved_session_is_left_out(self):
        old = session("a", state="done", updated=NOW - 500)
        new = session("b", state="working", parent="a", started=NOW - 520)
        self.check(False, old, [old, new])
        used_since = old | {"updated": NOW - 100}
        self.check(True, used_since, [used_since, new])


class Rows(unittest.TestCase):
    def text(self, entries, tree=True):
        return rows(entries, tree, panel.SYMBOL)

    def test_codex_startup_uses_the_folder_until_the_title_arrives(self):
        p = pane("w1:p1", "codex", cwd="/code/app")
        before = self.text(shown(p)[0])
        p["terminal_title_stripped"] = "app"
        self.assertEqual(before, self.text(shown(p)[0]))
        self.assertIn("֎ app", before["w1:p1"]["bg_title"])

    def test_sidebar_only_shows_published_rows(self):
        with mock.patch.object(panel.herdr, "rpc") as rpc:
            panel.set_view()
        self.assertEqual(rpc.call_args.kwargs["filter"], {"op": "exists", "field": {"token": "bg_sort"}})
        p = pane("w1:p1", "codex", "app")
        with mock.patch.object(panel.herdr, "set_tokens") as send:
            panel.publish(snapshot(p), shown(p)[0], True)
            p["tokens"] = send.call_args.args[1]
            self.assertEqual(p["tokens"]["bg_sort"], "000")
            self.assertIn("֎ app", p["tokens"]["bg_title"])
            for agent in ("codex", None):  # hidden or duplicate, then back to a shell
                send.reset_mock()
                panel.publish(snapshot(p | {"agent": agent}), [], True)
                send.assert_called_once_with("w1:p1", {"bg_sort": None})

    def test_tree(self):
        entries, _ = shown(
            pane("w1:p1", title="Fix login", status="done"), pane("w1:p2", "codex", bg_sid="b"),
            sessions=[session("a", "Fix login"), session("b", "Docs", state="blocked", note="Push it?", tool="codex")])
        r = self.text(entries)
        self.assertEqual(r["w1:p1"]["bg_group"], "▾ app  ✻ 1  ֎ 1")
        self.assertEqual(r["w1:p1"]["bg_title"], "├ 1 ✓ ✻ Fix login")
        self.assertIsNone(r["w1:p1"]["bg_meta"])  # the heading has the folder
        self.assertIsNone(r["w1:p1"]["bg_ask"])
        self.assertIsNone(r["w1:p2"]["bg_group"])
        self.assertEqual(r["w1:p2"]["bg_title"], "\u2800\u2800└ 2 ▲ ֎ Docs")
        self.assertTrue(r["w1:p2"]["bg_ask"].endswith("     Push it?"))

    def test_worktree_belongs_to_its_repository(self):
        entries, _ = shown(pane("w1:p1", title="A"), pane("w2:p1", title="C", cwd="/code/z"),
                           pane("w3:p1", title="B", cwd="/code/app/.claude/worktrees/x"), sessions=[
            session("a", "A", "/code/app"), session("b", "B", "/code/app/.claude/worktrees/x"), session("c", "C", "/code/z")])
        self.assertEqual([e["title"] for e in entries], ["A", "B", "C"])

    def test_same_folder_name_gets_its_parent(self):
        entries, _ = shown(pane("w1:p1", title="A", cwd="/one/app"), pane("w2:p1", title="B", cwd="/two/app"),
                           sessions=[session("a", "A", "/one/app"), session("b", "B", "/two/app")])
        self.assertEqual(list(headings(entries, panel.SYMBOL).values()), ["▾ one/app  ✻ 1", "▾ two/app  ✻ 1"])

    def test_flat_puts_what_needs_you_first(self):
        entries, _ = shown(pane("w1:p1", title="A"), pane("w1:p2", title="B", status="working"), pane("w1:p3", title="C"),
                           sessions=[session("a", "A"), session("b", "B", state="working"), session("c", "C", state="blocked")], tree=False)
        self.assertEqual([e["title"] for e in entries], ["C", "B", "A"])
        row = self.text(entries, False)["w1:p3"]
        self.assertEqual(row["bg_title"], "1 ▲ ✻ C")
        self.assertTrue(row["bg_meta"].endswith(" /code/app"))  # no heading there

    def test_only_idle_rows_fade_after_eight_hours(self):
        p = pane("w1:p1", "codex", "Review")
        t = {"id": "a", "status": {"type": "idle"}, "name": "Review", "updatedAt": NOW}
        s = sources.parse_codex(t)
        for delta, icon in ((0, "◉"), (8 * 3600, "◉"), (8 * 3600 + 1, "○")):
            with mock.patch.object(time, "time", return_value=NOW + delta):
                e = panel.entry(p, s, {})
                self.assertEqual((e["state"], e["mark"]), ("idle", mark(s)))
                for tree in (True, False):
                    self.assertIn(f"1 {icon} ֎ Review", self.text([e], tree)["w1:p1"]["bg_title"])
        with mock.patch.object(time, "time", return_value=NOW + 9 * 3600):
            for status, icon in panel.ICON.items():
                e = panel.entry(p | {"agent_status": status}, s, {})
                self.assertEqual(panel.status_icon(e), icon)
                self.assertFalse(e["inactive"])
            for recent in (sources.parse_codex(t | {"updatedAt": NOW + 9 * 3600}),
                           sources.parse_codex(t | {"status": {"type": "active"}}),
                           sources.parse_codex(t | {"updatedAt": None, "createdAt": NOW}),
                           sources.parse_codex(t, open_elsewhere=True), None):
                self.assertEqual(panel.status_icon(panel.entry(p, recent, {})), "◉")

    def test_usage_gets_its_own_line(self):
        entries, _ = shown(pane("w1:p1", title="A"), sessions=[session("a", "A", state="working")])
        entries[0]["usage"] = "1h24m ↑ 58.5M ↓ 758.7k"
        self.assertEqual(self.text(entries)["w1:p1"]["bg_meta"], "\u2800     1h24m ↑ 58.5M ↓ 758.7k")
        self.assertTrue(self.text(entries, False)["w1:p1"]["bg_meta"].endswith("↓ 758.7k · /code/app"))

    def test_placeholder_name_is_still_claude(self):
        entries, _ = shown(pane("w1:p1", "claude-bg", bg_sid="a"), pane("w1:p2", "codex-bg", "Docs | app"),
                           sessions=[session("a", "A"), session("b", "Docs", tool="codex")])
        self.assertEqual([(e["tool"], e["title"]) for e in entries], [("claude", "A"), ("codex", "Docs")])

    def test_tokens_fit_herdrs_limit(self):
        entries, _ = shown(pane("w1:p1", bg_sid="a"), sessions=[session("a", "长" * 90, state="blocked", note="问" * 200)])
        self.assertTrue(all(len(v) <= 80 for v in self.text(entries)["w1:p1"].values() if v))

    def test_alias_and_hidden_pane(self):
        pi = pane("w1:p1", "pi", "pi")
        entries, _ = shown(pi, names={"pi:terminal:termw1:p1": "Scratch"})
        self.assertEqual((entries[0]["title"], entries[0]["native"]), ("Scratch", "pi"))
        self.assertEqual(shown(pi, hidden={"pi:terminal:termw1:p1": entries[0]["mark"]}), ([], ["w1:p1"]))

    def test_question_in_plain_text_shows_although_herdr_says_idle(self):
        entries, _ = shown(pane("w1:p1", title="A"), sessions=[session("a", "A", state="blocked")])
        self.assertEqual(entries[0]["state"], "blocked")


class Sources(unittest.TestCase):
    def test_claude_states(self):
        base = {"kind": "background", "id": "abc", "sessionId": "abc-1", "cwd": "/x"}
        for raw, want in (({"state": "working", "status": "busy"}, ("working", None)),
                          ({"state": "blocked", "status": "idle"}, ("blocked", None)),
                          ({"state": "working", "status": "waiting", "waitingFor": "permission prompt"},
                           ("blocked", "permission prompt")),
                          ({"state": "done"}, ("done", None))):
            s = sources.parse_claude(base | raw)
            self.assertEqual((s["state"], s["menu"]), want)

    def test_claude_start_time_alone_cannot_fade_a_session(self):
        x = {"kind": "background", "id": "abc", "state": "done", "startedAt": 1000}
        job = {"lastTerminalAt": "2026-12-20T01:00:00Z", "updatedAt": "2026-12-20T02:00:00Z"}
        self.assertEqual(sources.parse_claude(x, job)["idle_since"], sources.timestamp(job["updatedAt"]))
        for missing in ({}, {"updatedAt": job["updatedAt"]}, {"lastTerminalAt": "unknown"}):
            self.assertIsNone(sources.parse_claude(x, missing)["idle_since"])
        for change in ({"state": "working"}, {"state": "blocked"}, {"status": "busy"}):
            self.assertIsNone(sources.parse_claude(x | change, job)["idle_since"])

    def test_claude_note(self):
        x = {"kind": "background", "id": "abc", "sessionId": "abc-1", "state": "blocked", "status": "idle"}
        self.assertEqual(sources.parse_claude(x, {"detail": "Merge **both**?"})["note"], "Merge both?")
        self.assertEqual(sources.parse_claude(x)["note"], "Waiting for you: an answer")
        menu = x | {"status": "waiting", "waitingFor": "permission prompt"}
        self.assertEqual(sources.parse_claude(menu, {"detail": "starting…"})["note"], "Waiting for you: permission prompt")
        self.assertEqual(sources.parse_claude(menu, {"needs": "approve Bash: ls"})["note"], "approve Bash: ls")
        self.assertEqual(sources.parse_claude(menu, {"needs": "answer: Red?"})["note"], "Red?")
        self.assertEqual(sources.parse_claude(x | {"state": "done"}, {"output": {"result": "ok"}})["note"], "ok")

    def test_codex_states(self):
        t = {"id": "0199-x", "cwd": "/x", "updatedAt": 5, "name": "n"}
        active = t | {"status": {"type": "active", "activeFlags": ["waitingOnApproval"]}}
        self.assertTrue(sources.parse_codex(active)["menu"])
        self.assertEqual(sources.parse_codex(t | {"status": {"type": "idle"}})["state"], "done")
        self.assertFalse(sources.parse_codex(t, open_elsewhere=True)["background"])
        self.assertIsNone(sources.parse_codex(t | {"parentThreadId": "p"}))
        self.assertIsNone(sources.parse_codex(t | {"ephemeral": True}))

    @mock.patch("time.time", return_value=NOW)
    def test_unloaded_codex_needs_a_finished_turn(self, clock):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "log.jsonl"
            t = {"id": "old", "path": str(path), "status": {"type": "notLoaded"}, "updatedAt": NOW - 86400}
            self.assertIsNone(sources.parse_codex(t)["idle_since"])
            for event, expected in (("task_complete", t["updatedAt"]), ("user_message", None),
                                    ("task_started", None), ("turn_aborted", t["updatedAt"])):
                with path.open("a") as f:
                    f.write(json.dumps({"type": "event_msg", "timestamp": "2026-12-20T01:00:00Z",
                                        "payload": {"type": event}}) + "\n")
                self.assertEqual(sources.parse_codex(t)["idle_since"], expected)
            path.write_text('{"type":')
            self.assertIsNone(sources.parse_codex(t)["idle_since"])

    def test_codex_filters_helpers_but_keeps_independent_forks(self):
        t = {"id": "fork", "sessionId": "root", "forkedFromId": "root"}
        root = session("root", tool="codex", updated=NOW)
        fork = sources.parse_codex(t | {"createdAt": NOW})
        self.assertEqual(sources.session_key(fork), "codex:fork")
        self.assertTrue(wanted(root, [root, fork], {}, NOW))
        for fields in ({"source": {"subAgent": {"other": "guardian"}}}, {"threadSource": "tui_side_chat"},
                       {"attachedToThreadId": "root"}):
            self.assertIsNone(sources.parse_codex(t | fields))

    def test_one_broken_source_keeps_the_other(self):
        with mock.patch.object(sources, "claude_sessions", side_effect=RuntimeError("boom")), \
                mock.patch.object(sources, "codex_sessions", return_value=[session("c", tool="codex")]):
            found, errors = sources.collect()
        self.assertEqual(([s["id"] for s in found], errors), (["c"], {"claude": "boom"}))

    def test_no_reply_while_a_menu_is_on_screen(self):
        x = {"kind": "background", "id": "abc", "sessionId": "abc-1", "status": "waiting", "waitingFor": "dialog open"}
        with mock.patch.object(sources, "claude_agents", return_value=[x]), \
                mock.patch.object(sources.pty, "fork", side_effect=AssertionError("typed into a menu")):
            with self.assertRaisesRegex(sources.NotSent, "dialog open"):
                sources.reply(session("abc-1"), "1")

    def test_refusals(self):
        own, pi = session("a", background=False), {"tool": "pi"}
        self.assertIsNone(sources.refusal("archive", session("a"), []))
        self.assertIsNone(sources.refusal("archive", own, ["w1:p1"]))
        self.assertIsNone(sources.refusal("archive", pi, ["w1:p1"]))
        self.assertIsNone(sources.refusal("delete", session("a", tool="codex"), []))
        self.assertIn("outside herdr", sources.refusal("archive", own, []))
        self.assertIn("no permanent delete", sources.refusal("delete", session("a"), ["w1:p1"]))
        self.assertIn("Only Codex", sources.refusal("delete", pi, ["w1:p1"]))

    def test_question_names_what_it_closes(self):
        ask = sources.question("archive", session("a"), "Fix", "working", ["its tab “Fix”"])
        for part in ("Archive “Fix”? y/n", "still working", "Also closes its tab “Fix”.", "conversation is kept"):
            self.assertIn(part, ask)
        self.assertTrue(sources.question("archive", {"tool": "pi"}, "Pi", "idle", []).startswith("Close “Pi”?"))

    def test_archive_never_forces(self):
        done = mock.Mock(returncode=1, stderr="uncommitted changes", stdout="")
        with mock.patch.object(sources.subprocess, "run", return_value=done) as run:
            with self.assertRaisesRegex(RuntimeError, "uncommitted changes"):
                sources.remove("archive", session("abcdefgh-1"))
        self.assertEqual(run.call_args[0][0], ["claude", "rm", "abcdefgh"])


class Usage(unittest.TestCase):
    def log(self, tool, *lines):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        log = usage.Log(tool, Path(d.name) / "log.jsonl")
        log.path.write_text("")
        self.add(log, *lines)
        return log

    def add(self, log, *lines):
        with open(log.path, "a") as f:
            f.writelines(json.dumps(x) + "\n" for x in lines)
        log.read()

    @staticmethod
    def said(id, fresh, cached, out, **more):
        return {"type": "assistant", "message": {"id": id, "usage": {
            "input_tokens": fresh, "cache_read_input_tokens": cached, "output_tokens": out}}} | more

    @staticmethod
    def asked(turn, minute, **more):
        return {"type": "user", "uuid": "u", "turnPromptId": turn, "timestamp": f"2026-12-20T05:{minute}:00Z"} | more

    def test_claude_counts_a_message_once_and_goes_on_where_it_was(self):
        log = self.log("claude", self.asked("t1", 10), self.said("m1", 1, 10, 2), self.said("m1", 1, 10, 5),
                       self.said("m9", 100, 100, 100, isSidechain=True))
        self.assertEqual(log.spent, {"m1": (11, 5)})
        self.add(log, self.said("m2", 1, 20, 3))
        self.assertEqual(log.spent, {"m1": (11, 5), "m2": (21, 3)})

    def test_half_a_line_waits_for_the_rest(self):
        log, whole = self.log("claude"), json.dumps(self.said("m1", 1, 0, 2)) + "\n"
        for part in (whole[:30], whole[30:]):
            self.assertEqual(log.spent, {})
            with open(log.path, "a") as f:
                f.write(part)
            log.read()
        self.assertEqual(log.spent, {"m1": (1, 2)})

    def test_claude_turn(self):
        log = self.log("claude", self.asked("t1", 10), self.asked("t1", 30))  # the second is from compacting
        self.assertEqual(log.since, sources.timestamp("2026-12-20T05:10:00Z"))
        self.add(log, {"type": "system", "subtype": "turn_duration", "durationMs": 1})
        self.assertIsNone(log.since)
        self.add(log, self.asked(None, 40, origin={"kind": "task-notification"}))
        self.assertEqual(log.since, sources.timestamp("2026-12-20T05:40:00Z"))

    def test_codex(self):
        def event(**p):
            return {"type": "event_msg", "timestamp": "2026-12-20T05:00:00Z", "payload": p}
        log = self.log("codex", event(type="task_started", started_at=50), event(type="token_count", info=None),
                       *(event(type="token_count", info={"total_token_usage": {"input_tokens": n, "output_tokens": 1}})
                         for n in (5, 9)))
        self.assertEqual((log.since, log.spent), (50, {"all": (9, 1)}))
        self.add(log, event(type="task_complete"))
        self.assertIsNone(log.since)

    def test_unsupported_or_unreadable_has_none(self):
        self.assertEqual(usage.line(None, True), "")
        self.assertEqual(usage.line(session("a", tool="codex", log="/nope"), True), "")


class Repo(unittest.TestCase):
    def test_status_in_words(self):
        self.assertEqual(repo.status("# branch.oid 1234567890\n# branch.head main\n"), ["main", "clean"])
        self.assertEqual(repo.status(
            "# branch.oid 1234567890\n# branch.head (detached)\n# branch.ab +2 -1\n1 M. N...\n1 MM N...\n"
            "2 .R N...\nu UU N...\n? x\n"),
            ["no branch, at 12345678", "2 ahead", "1 behind", "1 conflicted, 2 staged, 2 changed, 1 untracked"])

    def test_worktree_and_missing_folder(self):
        with tempfile.TemporaryDirectory() as d:
            app, tree = os.path.join(os.path.realpath(d), "app"), os.path.join(os.path.realpath(d), "tree")
            os.mkdir(app)
            self.assertEqual(repo.describe(app), "")
            repo.git(app, "init", "-q", "-b", "main")
            repo.git(app, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                     "commit", "-q", "--allow-empty", "-m", "x")
            repo.git(app, "worktree", "add", "-q", "-b", "fix", tree)
            self.assertEqual(repo.describe(app), "main · clean")
            self.assertTrue(repo.describe(tree).startswith("fix · clean · worktree of "))
        self.assertIn("no longer exists", repo.describe(tree))


class Store(unittest.TestCase):
    def test_scope_existing_settings_only_for_unambiguous_keys(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "STATE", Path(d)):
            store.set_alias("a", "Old")
            store.set_alias("claude:a", "New")
            store.set_draft("a", "Unsent")
            store.set_draft("b", "Unknown owner")
            with store.edit("hidden") as hidden:
                hidden["/pi.jsonl"] = "rest:"
            pairs = {("a", "claude:a"), ("b", "codex:b"), ("b", "claude:b"), ("/pi.jsonl", "pi:c")}
            store.scope_sessions(pairs)
            store.scope_sessions(pairs)
            self.assertEqual(store.load("aliases")["claude:a"], "New")
            self.assertEqual(store.load("drafts"), {"claude:a": "Unsent", "b": "Unknown owner"})
            self.assertEqual(store.load("hidden"), {"pi:c": "rest:"})

    def test_edit_saves_and_empty_removes(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "STATE", Path(d)):
            store.set_alias("a", "登录")
            self.assertEqual(store.load("aliases"), {"a": "登录"})
            store.set_alias("a", "")
            self.assertEqual(store.load("aliases"), {})
            (Path(d) / "aliases.json").write_text("{broken")
            self.assertEqual(store.load("aliases"), {})


class Text(unittest.TestCase):
    def test_clip_and_wrap_count_cells(self):
        self.assertEqual(text.clip("蛮族之王SP", 7), "蛮族之…")
        self.assertEqual(text.wrap("one two 三四五六", 7), ["one two", "三四五", "六"])
        self.assertEqual(text.wrap("a\n\nb", 9), ["a", "", "b"])
        self.assertEqual(text.clean("a\x1b[31m\tb\ue4c0"), "a [31m b\ue4c0")

    def test_numbers(self):
        self.assertEqual([text.count(n) for n in (0, 940, 12_000, 758_704, 999_960, 58_500_000)],
                         ["0", "940", "12k", "758.7k", "1M", "58.5M"])
        self.assertEqual([text.span(n) for n in (5, 600, 5040, 100_000)], ["<1m", "10m", "1h24m", "27h46m"])

    def test_field(self):
        f = card.Line("ab")
        for k in ("left", "X", "home", "delete", ("paste", "你\n\x1b好")):
            f.press(k)
        self.assertEqual((f.text, f.at), ("你\n好Xb", 3))
        self.assertEqual(f.show(10, 4), (["你", "好Xb "], (1, 2)))
        self.assertEqual(card.Line("x" * 25).show(10, 2), (["x" * 10, "xxxxx "], (1, 5)))


class Keys(unittest.TestCase):
    def terminal(self, data):
        r, w = os.pipe()
        os.write(w, data)
        t = card.Terminal()
        t.fd, t.buf, t.last = r, "", None
        t.decode = card.codecs.getincrementaldecoder("utf-8")("replace").decode
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        return t

    def test_keys(self):
        t = self.terminal("\x1b[A1\r\x7f中\x1b[200~r\r\nd\x1b[201~\x1b[<0;1;1Mq\x1b".encode())
        got = [t.key(0.1) for _ in range(9)]
        self.assertEqual(got, ["up", "1", "enter", "backspace", "中", ("paste", "r\nd"), ("mouse", "left", 0, 0), "q", "esc"])
        self.assertIsNone(t.key(0))


class Removing(unittest.TestCase):
    """What happens to a session and its panes, in which order."""

    def run_it(self, action, s, panes, left=(), refused=None):
        done, alive = [], list(left)

        def rpc(method, **p):
            done.append((method, p["pane_id"]))
            return {"process_info": {"foreground_processes": [{"pid": 7}]}}

        def record(action, s):
            done.append((action, s["id"]))
            if refused:
                raise RuntimeError(refused)
            return "Done."

        with mock.patch.object(panel.herdr, "rpc", rpc), mock.patch.object(panel.sources, "remove", record), \
                mock.patch.object(panel.herdr, "snapshot", lambda: snapshot(*panes)), \
                mock.patch.object(panel.herdr, "set_tokens", lambda p, tokens: done.append((*tokens, p))), \
                mock.patch.object(panel, "alive", lambda pid: bool(alive) and alive.pop(0)):
            try:
                panel.remove(action, s, ["w1:p1", "w1:p2"], wait_s=0)
            except RuntimeError as e:
                done.append(str(e))
        return done

    def test_background_goes_first_and_then_every_pane(self):
        panes = [pane("w1:p1", "claude-bg", bg_sid="a"), pane("w1:p2"), pane("w1:p3")]
        self.assertEqual(self.run_it("archive", session("a"), panes),
                         [("archive", "a"), ("bg_gone", "w1:p1"), ("pane.close", "w1:p2")])

    def test_refused_archive_closes_nothing(self):
        self.assertEqual(self.run_it("archive", session("a"), [pane("w1:p1")], refused="unsaved"),
                         [("archive", "a"), "unsaved"])

    def test_session_in_a_pane_stops_before_its_record_moves(self):
        s, panes = session("c", tool="codex", background=False), [pane("w1:p1", "codex")]
        start = [("pane.process_info", "w1:p1"), ("pane.process_info", "w1:p2"), ("pane.close", "w1:p1")]
        self.assertEqual(self.run_it("delete", s, panes), [*start, ("delete", "c")])
        stuck = self.run_it("delete", s, panes, left=[True] * 9)
        self.assertEqual(stuck[:3], start)
        self.assertIn("hasn't stopped", stuck[3])
        self.assertEqual(self.run_it("archive", {"tool": "pi"}, panes), start)


class List(unittest.TestCase):
    """The popup against a pretend herdr."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.snap = snapshot(
            pane("w1:p1", title="A", cwd="/code/a"), pane("w1:p2", title="B", cwd="/code/b", status="working"),
            pane("w1:p3", title="C", cwd="/code/b"), pane("w1:p4", "pi", "Pi", cwd="/code/b"))
        sessions = [session("a", "A", "/code/a", state="blocked"), session("b", "B", "/code/b", state="working"),
                    session("c", "C", "/code/b"), session("old", "Old", "/code/c")]
        for where, name, value in ((store, "STATE", Path(d.name)), (card.herdr, "snapshot", lambda: self.snap),
                                   (card.panel, "server_file", lambda kind: Path(d.name) / "s.json"),
                                   (card.threading, "Thread", mock.Mock())):
            patched = mock.patch.object(where, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        (Path(d.name) / "s.json").write_text(json.dumps({"sessions": sessions, "running": {}, "errors": {}}))
        self.card = card.Card("w1:p4")
        self.card.remove, self.card.open = mock.Mock(), mock.Mock()
        self.card.load()
        self.card.pick_first()

    def keys(self):
        return [key for key, _ in self.card.rows]

    def press(self, *keys):
        for k in keys:
            self.card.press(k)
            self.card.screen(120, 40)

    def line(self, key):
        self.card.screen(120, 40)
        return next(y for y, k in self.card.spots.items() if k == key)

    def test_active_then_all_and_back(self):
        active = ["/code/a", "claude:a", "/code/b", "claude:b", "pi:terminal:termw1:p4"]
        self.assertEqual((self.keys(), self.card.picked), (active, "claude:a"))
        self.press("A")
        self.assertEqual(self.keys(), ["/code/a", "claude:a", "/code/b", "claude:b", "claude:c",
                                       "pi:terminal:termw1:p4", "/code/c", "claude:old"])
        self.press("a")
        self.assertEqual(self.keys(), active)

    def test_idle_brightness_in_list_and_details(self):
        self.press("a")
        self.card.pick("claude:c")
        e = self.card.entry()
        for inactive, icon, row, title in ((False, "◉", "1;7", "1"), (True, "○", "2;7", "1;2")):
            e["inactive"] = inactive
            line = next(line for line in self.card.list_rows(90, 12) if f"{icon} C" in line)
            self.assertTrue(line.startswith(f"\x1b[{row}m"))
            self.assertTrue(self.card.details(e, 90, 6)[0].startswith(f"\x1b[{title}m{icon} C"))
        self.press("a")
        self.assertNotIn("claude:c", self.keys())

    def test_search_folder_or_session_title(self):
        store.set_alias("claude:old", "登录排查")
        self.assertIn("/ search", "  ".join(self.plain(self.card.footer(118)[0])).split("  "))
        self.press("/", *"/CODE/B")
        self.assertEqual(self.keys(), ["claude:b", "claude:c", "pi:terminal:termw1:p4"])
        self.press("ctrl+u", *"old")
        self.assertEqual(self.keys(), ["claude:old"])
        self.press("ctrl+u", ("paste", "/code/c 登录"), "enter")
        self.assertEqual(self.keys(), ["claude:old"])
        self.assertIsNone(self.card.ask)
        self.press("/", "x")
        self.assertEqual(self.keys(), [])
        self.press("esc")
        self.assertIn("/code/a", self.keys())
        self.assertEqual(self.card.find, "")

    def test_long_search_fits_in_a_narrow_list(self):
        compact = " ".join(self.plain(self.card.screen(40, 6)[0]))
        self.assertIn("1 ▲ A", compact)
        self.assertIn("/ search", compact)
        query = "/code/项目/with-a-long-folder-name"
        self.press("/", ("paste", query))
        lines = self.plain(self.card.screen(40, 12)[0])
        self.assertLessEqual(max(map(text.width, lines)), 40)
        self.assertIn("/ /code/项目", lines[0])
        self.assertEqual(self.card.find, query)

    def test_same_id_in_two_tools_keeps_separate_actions(self):
        data = json.loads((store.STATE / "s.json").read_text())
        data["sessions"].append(session("a", "Codex", tool="codex", state="working"))
        (store.STATE / "s.json").write_text(json.dumps(data))
        self.snap["panes"].append(pane("w1:p5", "codex", "Codex | app", status="working"))
        store.set_alias("claude:a", "Claude alias")
        store.set_draft("claude:a", "Claude draft")
        self.card.load()
        self.assertEqual(self.card.entry()["title"], "Claude alias")
        self.assertEqual(self.card.panes(self.card.entry()), ["w1:p1"])
        self.press(" ", "a")
        self.card.pick("codex:a")
        e = self.card.entry()
        self.assertEqual((e["title"], self.card.panes(e)), ("Codex", ["w1:p5"]))
        self.assertNotIn("codex:a", store.load("hidden"))
        self.assertEqual(sources.open_argv(e["session"]), ["codex", "resume", "a"])
        self.press("r")
        self.assertEqual(self.card.ask[3].text, "")

    def test_show_a_closed_codex_tab_from_the_full_list(self):
        data = json.loads((store.STATE / "s.json").read_text())
        data["sessions"].append(session("a", "Review", tool="codex"))
        (store.STATE / "s.json").write_text(json.dumps(data))
        with store.edit("hidden") as hidden:
            hidden["codex:a"] = "closed"
        self.card.load()
        self.press("a")
        self.card.pick("codex:a")
        e = self.card.entry()
        self.assertIn((" ", "Show"), self.card.menu(e))
        self.press(" ")
        self.assertNotIn("codex:a", store.load("hidden"))
        with store.edit("hidden") as hidden:
            hidden["codex:a"] = "closed"
        with mock.patch.object(panel, "place", return_value="w1:p8") as place, \
                mock.patch.object(card.herdr, "rpc") as rpc:
            card.Card.open(self.card, e)
        place.assert_called_once_with(e["session"], "Review", self.snap, open_now=True)
        rpc.assert_called_once_with("agent.focus", target="w1:p8")
        self.assertNotIn("codex:a", store.load("hidden"))

    def test_a_session_you_look_at_stays_listed(self):
        self.snap["panes"][1]["agent_status"] = "idle"
        data = json.loads((store.STATE / "s.json").read_text())
        data["sessions"][1]["state"] = "idle"
        (store.STATE / "s.json").write_text(json.dumps(data))
        self.card.load()
        self.assertIn("claude:b", self.keys())

    def test_folding_is_remembered(self):
        self.press("left")
        self.assertEqual((self.keys(), self.card.picked),
                         (["/code/a", "/code/b", "claude:b", "pi:terminal:termw1:p4"], "/code/a"))
        self.assertEqual(store.load("options")["folded"], ["/code/a"])
        self.assertIn("▸ a  ✻ 1  ▲ 1", self.card.list_rows(100, 20)[1])
        self.press("enter")
        self.assertIn("claude:a", self.keys())

    def test_hidden_session_keeps_its_pane(self):
        self.press(" ")
        self.assertNotIn("claude:a", self.keys())
        self.press("a")
        self.assertEqual(next(e for k, e in self.card.rows if k == "claude:a")["pane"], "w1:p1")

    def test_only_y_confirms(self):
        for key, calls in (("n", 0), ("enter", 0), ("x", 0), (("paste", "y"), 0), (("mouse", "left", 3, 3), 0), ("y", 1)):
            self.card.ask = None
            self.press("x")
            self.assertEqual(self.card.ask[0], "confirm")
            self.press(key)
            self.assertEqual(self.card.remove.call_count, calls, key)

    def test_confirms_what_was_asked_about(self):
        self.press("x")
        self.card.picked = "claude:b"  # the list changed while the question was open
        self.press("y")
        action, e, panes = self.card.remove.call_args[0]
        self.assertEqual((action, e["key"], panes), ("archive", "claude:a", ["w1:p1"]))

    def test_right_click_menu(self):
        y = self.line("claude:b")
        self.press(("mouse", "right", 9, y), ("mouse", None, 9, y))
        self.assertEqual((self.card.picked, self.card.ask[0]), ("claude:b", "menu"))
        row, col, *_ = self.card.box
        self.press(("mouse", "left", col + 2, row + 6), ("mouse", None, col + 2, row + 6))
        self.assertEqual((self.card.ask[0], self.card.ask[1], self.card.ask[2]["key"]),
                         ("confirm", "archive", "claude:b"))
        self.press("y")
        self.assertEqual(self.card.remove.call_count, 1)

    def test_click_beside_the_menu_only_closes_it(self):
        self.press("m", ("mouse", "left", 100, self.line("claude:b")))
        self.assertEqual((self.card.ask, self.card.picked), (None, "claude:a"))

    def test_clicks(self):
        y = self.line("claude:b")
        self.press(("mouse", "left", 9, y))
        self.assertEqual((self.card.picked, self.card.open.call_count), ("claude:b", 0))
        self.press(("mouse", "left", 9, y))
        self.assertEqual(self.card.open.call_count, 1)
        self.press(("mouse", "left", 9, self.line("/code/b")))
        self.assertNotIn("claude:b", self.keys())

    def test_list_follows_the_selection_but_lets_you_scroll(self):
        self.press("a")
        self.card.pick("claude:old")
        self.card.list_rows(80, 4)
        self.assertIn("claude:old", self.card.spots.values())
        self.card.mouse("wheel up", 0, 0)
        self.card.mouse("wheel up", 0, 0)
        self.card.list_rows(80, 4)
        self.assertIn("/code/a", self.card.spots.values())

    def test_screens_fit(self):
        for w, h in ((120, 40), (60, 12), (40, 6)):
            for k in ("x", "m", "n", "?", "r", "/"):
                self.card.ask = None
                self.card.press(k)
                lines, _, over = self.card.screen(w, h)
                plain = [card.re.sub(r"\x1b\[[0-9;]*m", "", line) for line in lines]
                self.assertEqual(len(lines), h, (w, h, k))
                if k != "?":
                    self.assertLessEqual(max(map(text.width, plain)), w, (w, h, k))

    @staticmethod
    def plain(lines):
        return [card.re.sub(r"\x1b\[[0-9;]*m", "", line) for line in lines]

    def test_key_line_breaks_between_keys(self):
        for w in (120, 70, 40, 20):
            lines = self.plain(card.hints(w))
            self.assertLessEqual(max(map(text.width, lines)), w)
            self.assertEqual("  ".join(lines), "  ".join(f"{key} {what}" for key, what in card.HINTS))

    def test_new_tab_has_the_agent_icon_before_the_client_starts(self):
        made = {"root_pane": {"pane_id": "w1:p5"}, "tab": {"tab_id": "w1:t5"}}
        with mock.patch.object(card.shutil, "which", return_value="/bin/agy"), \
                mock.patch.object(card.herdr, "rpc", return_value=made) as rpc:
            self.press("n", "3")
        rpc.assert_any_call("tab.create", workspace_id="w1", cwd="/code/b", label="Λ agy", focus=False)
        rpc.assert_any_call("pane.report_metadata", pane_id="w1:p5", source=panel.herdr.SOURCE,
                            tokens={"bg_label": "Λ agy"})
        rpc.assert_any_call("pane.send_input", pane_id="w1:p5", text="agy", keys=["enter"])

    def test_pin_keeps_the_alert_and_name(self):
        before = self.keys()
        self.press("p")
        self.assertEqual((self.keys(), self.card.picked), (before, "claude:a"))
        lines = self.plain(self.card.screen(120, 40)[0])
        self.assertEqual(sum("▲ ⭐ A" in line for line in lines), 2)  # row and details
        self.press("e")
        self.assertEqual(self.card.ask[3].text, "A")
        self.press("esc", "t")
        self.assertIn("▲ ⭐ A", self.plain(self.card.list_rows(80, 10))[1])
        self.assertIn(("p", "Unpin"), self.card.menu(self.card.entry()))
        self.press("m", "p")
        self.assertEqual(store.load("pins"), {})
        self.assertFalse(self.card.entry()["pinned"])

    def test_pin_from_menu_survives_reopening_the_list(self):
        self.press(("mouse", "right", 9, self.line("claude:b")))
        row, col, *_ = self.card.box
        self.press(("mouse", "left", col + 2, row + 3))
        self.press("a")
        self.card.pick("claude:old")
        self.press("p")
        reopened = card.Card("w1:p4")
        reopened.show_all(True)
        self.assertEqual([e["key"] for e in reopened.entries if e["pinned"]], ["claude:b", "claude:old"])

    def test_pin_fits_in_a_narrow_flat_list(self):
        store.set_alias("claude:a", "登录异常排查" * 10)
        self.press("p", "t")
        lines = self.plain(self.card.screen(40, 12)[0])
        self.assertIn("1 ▲ ⭐ 登录", lines[1])
        self.assertLessEqual(max(map(text.width, lines)), 40)

    def test_rename(self):
        self.assertIn("e rename", self.plain(card.hints(120))[0])
        for keys in (("e",), ("m", "e")):
            self.press(*keys, "ctrl+u", *"New", "enter")
            self.assertEqual(self.card.entry()["title"], "New")
            self.press("e", "ctrl+u", "enter")
            self.assertEqual(self.card.entry()["title"], "A")

    def test_usage_and_git_of_the_selected_session(self):
        self.card.pick("claude:b")
        self.card.facts = {("usage", "claude:b", True): ("24m ↑ 5M ↓ 7k", float("inf")),
                           ("git", "/code/b"): ("main · clean", float("inf"))}
        row = self.line("claude:b")
        lines = self.card.screen(120, 40)[0]
        self.assertIn("24m ↑ 5M ↓ 7k", lines[row])
        details = "\n".join(lines[row + 1:])
        for part in ("24m ↑ 5M ↓ 7k", os.path.realpath("/code/b"), "main · clean"):
            self.assertIn(part, details)

    def test_result_of_a_removal(self):
        e, child = self.card.entry(), mock.Mock()
        self.card.results.put(("finished", "archive", e, None, "uncommitted changes", child))
        self.card.take_results()
        self.assertIn("uncommitted changes", self.card.note[0])
        self.assertIn("claude:a", self.keys())
        self.card.results.put(("finished", "archive", e, "Archived.", None, child))
        self.card.take_results()
        self.assertNotIn("claude:a", self.keys())


class Upkeep(unittest.TestCase):
    """The watcher against a pretend herdr."""

    def tick(self, w, snap, refuse=()):
        calls = []

        def rpc(method, **params):
            calls.append((method, params))
            if params.get("cwd") in refuse:
                raise panel.herdr.HerdrError({"message": "no"})
            return {"plugin_pane": {"pane": {"pane_id": "w1:p9", "tab_id": "w1:t9"}}}

        with mock.patch.object(panel.herdr, "rpc", rpc), mock.patch.object(panel.herdr, "snapshot", lambda: snap):
            w.tick()
        return [(m, p) for m, p in calls if m != "pane.report_metadata"]

    def watcher(self, *sessions):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        patched = mock.patch.object(store, "STATE", Path(d.name))
        patched.start()
        self.addCleanup(patched.stop)
        w = panel.Watcher()
        for s in sessions:
            w.found[s["tool"]].append(s | {"updated": time.time()})
        return w

    def test_app_mirrors_visible_panel_without_conversation_data(self):
        w = self.watcher(session("a", "Docs", state="blocked", note="改标题吗？"),
                         session("b", "Test", note="private result"))
        store.set_alias("claude:a", "Readme")
        with store.edit("pins") as pins:
            pins["claude:a"] = True
        snap = snapshot(pane("w1:p1", bg_sid="a"), pane("w1:p2", bg_sid="a", focused=True),
                        pane("w1:p3", bg_sid="b"), pane("w1:p4", "pi", "Build", status="working"))
        for i, p in enumerate(snap["panes"], 1):
            p["terminal_id"] = f"term_{i}"
        path = store.STATE / "app" / panel.server_file("panel").name
        self.tick(w, snap)
        self.assertFalse(path.exists())
        path.parent.mkdir()
        self.tick(w, snap)
        data = json.loads(path.read_text())
        self.assertEqual([(r["title"], r["state"], r["question"]) for r in data["rows"]],
                         [("⭐ Readme", "blocked", "改标题吗？"), ("Test", "idle", ""),
                          ("Build", "working", "")])
        self.assertNotIn("private result", path.read_text())
        self.assertNotIn("/code/", path.read_text())
        self.assertNotIn("w1:p", path.read_text())
        self.assertEqual([r["terminal"] for r in data["rows"]], ["term_2", "term_3", "term_4"])
        self.assertEqual([r["placeholder"] for r in data["rows"]], [True, True, False])
        self.assertEqual(data["socket"], panel.herdr.SOCKET)
        snap["panes"][1]["tokens"]["bg_live"] = "1"
        self.tick(w, snap)
        self.assertFalse(json.loads(path.read_text())["rows"][0]["placeholder"])
        self.tick(w, snapshot())
        self.assertEqual(json.loads(path.read_text())["rows"], [])

    def test_app_heartbeat_and_write_failure(self):
        w = self.watcher()
        (store.STATE / "app").mkdir()
        with mock.patch.object(store, "write", side_effect=OSError) as write:
            w.share_panel([])
            w.share_panel([])
            self.assertEqual(write.call_count, 1)
        w.polls += 1
        w.errors["claude"] = "private details"
        w.share_panel([])
        data = json.loads((store.STATE / "app" / panel.server_file("panel").name).read_text())
        self.assertEqual(data["errors"], ["claude"])
        self.assertGreater(data["at"], 0)

    def test_manual_codex_before_and_after_the_first_message(self):
        w = self.watcher()
        p = pane("w1:p1", "codex", "tmp", focused=True, cwd="/tmp")
        t = {"id": "new", "status": {"type": "idle"}, "cwd": p["cwd"], "name": None, "preview": "",
             "path": str(store.STATE / "pending.jsonl"), "updatedAt": int(time.time())}
        with mock.patch.object(sources, "CODEX_SOCK", store.STATE), \
                mock.patch.object(sources, "codex_lock_holders", return_value={}), \
                mock.patch.object(sources, "CodexClient") as client:
            replies = {"thread/loaded/list": {"data": ["new"]}, "thread/list": {"data": []},
                       "thread/read": {"thread": t}}
            client.return_value.__enter__.return_value.call.side_effect = lambda method, params: replies[method]
            for _ in range(3):
                w.polls += 1
                w.found["codex"] = sources.codex_sessions()
                self.assertNotIn("plugin.pane.open", dict(self.tick(w, snapshot(p))))
            self.assertEqual(sources.codex_sessions(include_old=True), [])
            self.assertEqual(len(shown(p, sessions=w.sessions)[0]), 1)

            t["preview"] = "Review"
            p["agent_session"] = {"value": "new"}
            w.found["codex"] = sources.codex_sessions()
            entries, _ = shown(p, sessions=w.sessions)
            self.assertEqual([(e["key"], e["title"]) for e in entries], [("codex:new", "Review")])

    def test_codex_keeps_real_threads_without_text_previews(self):
        self.watcher()
        saved = store.STATE / "saved.jsonl"
        saved.touch()
        threads = {"listed": {}, "saved": {"path": str(saved)}, "fork": {"forkedFromId": "saved"},
                   "busy": {"status": {"type": "active"}}, "named": {"name": "Review"}, "empty": {}}
        for tid, t in threads.items():
            t["id"] = tid
            t.setdefault("status", {"type": "idle"})

        def call(method, params):
            if method == "thread/loaded/list":
                return {"data": list(threads)}
            if method == "thread/list":
                return {"data": [threads["listed"]]}
            return {"thread": threads[params["threadId"]]}

        with mock.patch.object(sources, "CODEX_SOCK", store.STATE), \
                mock.patch.object(sources, "codex_lock_holders", return_value={}), \
                mock.patch.object(sources, "CodexClient") as client:
            client.return_value.__enter__.return_value.call.side_effect = call
            self.assertEqual({s["id"] for s in sources.codex_sessions()}, set(threads) - {"empty"})

    def test_codex_question_keeps_the_same_tab_and_alert(self):
        s = session("a", "Fix | docs", "/tmp", tool="codex", state="working")
        w = self.watcher(s)
        for prefix in ("", "[ . ] Action Required | ", "[ ! ] Action Required | ", ""):
            status = "blocked" if prefix else "working"
            p = pane("w1:p1", "codex", prefix + "Fix | docs | tmp", cwd="/tmp", status=status,
                     bg_label="֎ Fix | docs")
            w.polls += 1
            snap = snapshot(p)
            snap["tabs"][0]["label"] = p["tokens"]["bg_label"]
            self.assertEqual(self.tick(w, snap), [])
            entries, _ = shown(p, sessions=[s])
            self.assertEqual([(e["key"], e["state"]) for e in entries], [("codex:a", status)])

    def test_poll_shares_only_the_binding_with_the_card(self):
        w = self.watcher()
        p = pane("w1:p1", "codex", "Compacting", status="working", bg_label="֎ Work")
        snap = snapshot(p)
        s = session("a", "Work", tool="codex", state="working")
        snap["tabs"][0]["label"] = p["tokens"]["bg_label"]
        info = {"foreground_processes": [{"pid": 2, "name": "codex", "argv": ["codex", "private prompt"]}]}
        with mock.patch.object(panel, "collect", return_value=([s], {})), \
                mock.patch.object(panel.herdr, "rpc", return_value={"process_info": info}), \
                mock.patch.object(panel.herdr, "snapshot", return_value=snap):
            p["agent_session"] = {"value": "a"}
            w.poll()
            del p["agent_session"]
            for _ in range(2):
                w.poll()
                self.assertEqual(self.tick(w, snap), [])
            data = panel.server_file("sessions").read_text()
            self.assertNotIn("private prompt", data)
            self.assertEqual(json.loads(data)["running"]["w1:p1"]["id"], "a")
            c = card.Card(p["pane_id"])
            c.load()
            self.assertEqual(c.owners, {"w1:p1": "codex:a"})
            self.assertEqual([e["key"] for e in c.entries], ["codex:a"])

    def test_waiting_live_client_keeps_herdr_alert(self):
        w = self.watcher(session("a", "A", tool="codex", state="working"))
        p = pane("w1:p1", "codex", status="blocked", bg_sid="a", bg_live="1", bg_label="֎ A")
        snap = snapshot(p)
        snap["tabs"][0]["label"] = p["tokens"]["bg_label"]
        self.assertEqual(self.tick(w, snap), [])

    def test_placeholder_keeps_native_id_and_tool(self):
        w = self.watcher(session("native", "Work", "/tmp", tool="codex", state="working"))
        snap = snapshot(pane("w1:p1", agent=None, cwd="/tmp"))
        with mock.patch.object(panel.herdr, "set_tokens") as tokens:
            self.tick(w, snap)
            w.polls += 1
            calls = self.tick(w, snap)
        opened = next(params for method, params in calls if method == "plugin.pane.open")
        record = json.loads(opened["env"]["ARGUS_SESSION"])
        self.assertEqual((record["id"], record["name"]), ("native", "Work"))
        meta = tokens.call_args.args[1]
        self.assertEqual((meta["bg_tool"], meta["bg_sid"]), ("codex", "native"))
        self.assertEqual(meta["bg_label"], "֎ Work")
        self.assertIn(("tab.rename", {"tab_id": "w1:t9", "label": "֎ Work"}), calls)
        p = pane("w1:p9", agent=None, cwd="/tmp", **meta)
        self.assertFalse(any(m in ("plugin.pane.open", "pane.close") for m, _ in self.tick(w, snapshot(p))))

    def test_one_refused_tab_does_not_stop_the_others(self):
        w = self.watcher(session("a", cwd="/usr"), session("b", cwd="/tmp"))
        snap = snapshot(pane("w1:p1", agent=None, cwd="/usr"), pane("w2:p1", agent=None, cwd="/tmp")) | {"layouts": []}
        self.assertEqual(self.tick(w, snap), [])  # only once it has held for two polls
        w.polls += 1
        opened = [p["cwd"] for m, p in self.tick(w, snap, refuse=["/usr"]) if m == "plugin.pane.open"]
        self.assertEqual(opened, ["/usr", "/tmp"])

    def test_closing_a_tab_hides_but_losing_its_workspace_does_not(self):
        s = session("a", state="done", ended="t1")
        w, own = self.watcher(s), pane("w1:p1", "claude-bg", bg_sid="a")
        other = pane("w1:p2", agent=None)
        self.tick(w, snapshot(own, other) | {"layouts": []})
        self.tick(w, snapshot(pane("w2:p1", agent=None)) | {"layouts": []})
        self.assertEqual(store.load("hidden"), {})
        self.tick(w, snapshot(own, other) | {"layouts": []})
        self.tick(w, snapshot(other) | {"layouts": []})
        self.assertEqual(store.load("hidden"), {"claude:a": mark(s)})

    def test_closing_a_foreground_codex_pane_survives_unlock_and_restart(self):
        thread = {"id": "a", "name": "Review", "cwd": "/tmp", "updatedAt": int(time.time()),
                  "status": {"type": "notLoaded"}}
        w = self.watcher(sources.parse_codex(thread, open_elsewhere=True))
        p = pane("w1:p1", "codex", focused=True) | {"agent_session": {"value": "a"}}
        other = pane("w1:p2", agent=None, cwd="/tmp")
        self.tick(w, snapshot(p, other))
        self.tick(w, snapshot(other))
        thread["updatedAt"] += 1
        s = sources.parse_codex(thread)
        for watcher in (w, panel.Watcher()):
            watcher.found["codex"] = [s]
            for _ in range(3):
                watcher.polls += 1
                self.assertEqual(self.tick(watcher, snapshot(other)), [])
        self.assertEqual(store.load("hidden"), {"codex:a": "closed"})
        self.tick(w, snapshot(p, other))  # explicit resume
        self.assertEqual(store.load("hidden"), {})

    def test_closing_the_last_codex_tab_while_the_thread_list_is_empty(self):
        w = self.watcher()
        p = pane("w1:p1", "codex-bg", bg_sid="a", bg_tool="codex")
        self.tick(w, snapshot(p))
        other = snapshot(pane("w2:p1", agent=None, cwd="/tmp"))
        self.tick(w, other)
        for state in ("working", "done", "idle"):
            w.polls += 1
            w.found["codex"] = [session("a", "Review", "/tmp", tool="codex", state=state, updated=time.time())]
            self.assertEqual(self.tick(w, other), [])
        self.assertEqual(store.load("hidden"), {"codex:a": "closed"})

    def test_moving_or_switching_codex_and_closing_a_duplicate_does_not_hide_it(self):
        w = self.watcher()
        a = pane("w1:p1", "codex") | {"agent_session": {"value": "a"}}
        b = pane("w2:p2", "codex") | {"agent_session": {"value": "a"}}
        self.tick(w, snapshot(a, b))
        self.tick(w, snapshot(b))
        self.tick(w, snapshot(a))
        a["agent_session"]["value"] = "b"
        self.tick(w, snapshot(a))
        self.assertEqual(store.load("hidden"), {})

    def test_codex_auto_close_does_not_hide_the_real_client(self):
        w = self.watcher(session("a", "Review", tool="codex"))
        p = pane("w1:p1", "codex", focused=True) | {"agent_session": {"value": "a"}}
        copy = pane("w1:p2", "codex-bg", bg_sid="a")
        calls = self.tick(w, snapshot(p, copy))
        self.assertIn(("pane.close", {"pane_id": "w1:p2"}), calls)
        self.tick(w, snapshot(p))
        self.assertEqual(store.load("hidden"), {})
        self.tick(w, snapshot(pane("w1:p3", agent=None)))
        self.assertEqual(store.load("hidden"), {"codex:a": "closed"})

    def test_codex_moves_after_workspace_close_but_stays_closed_after_a_quick_tab_close(self):
        w = self.watcher(session("a", "Review", "/tmp", tool="codex"))
        p = pane("w1:p1", "codex-bg", bg_sid="a")
        self.tick(w, snapshot(p, pane("w1:p2", agent=None)))
        elsewhere = snapshot(pane("w2:p1", agent=None, cwd="/tmp"))
        self.tick(w, elsewhere)
        self.assertEqual(store.load("hidden"), {})
        w.polls += 1
        self.assertIn("plugin.pane.open", [m for m, _ in self.tick(w, elsewhere)])
        # The replacement tab is closed before the next snapshot.
        self.assertEqual(self.tick(w, elsewhere), [])
        self.assertEqual(store.load("hidden"), {"codex:a": "closed"})

    def test_codex_space_hide_still_expires_on_activity(self):
        s = session("a", "Review", "/tmp", tool="codex")
        w = self.watcher(s)
        with store.edit("hidden") as hidden:
            hidden["codex:a"] = mark(s)
        snap = snapshot(pane("w1:p1", agent=None, cwd="/tmp"))
        self.tick(w, snap)
        w.found["codex"][0]["state"] = "blocked"
        self.tick(w, snap)
        self.assertEqual(store.load("hidden"), {})
        w.polls += 1
        self.assertIn("plugin.pane.open", [m for m, _ in self.tick(w, snap)])

    def test_archiving_closes_the_tab_without_hiding_the_session(self):
        # Else the session would stay out of the panel after you restore it.
        w, other = self.watcher(session("a")), pane("w1:p2", agent=None)
        self.tick(w, snapshot(pane("w1:p1", "claude-bg", bg_sid="a"), other) | {"layouts": []})
        gone = pane("w1:p1", "claude-bg", bg_sid="a", bg_gone="1") | {"focused": True}
        calls = self.tick(w, snapshot(gone, other) | {"layouts": []})
        self.assertIn(("pane.close", {"pane_id": "w1:p1"}), calls)
        self.tick(w, snapshot(other) | {"layouts": []})
        self.assertEqual(store.load("hidden"), {})

    def test_tab_follows_a_new_thread_before_its_name_arrives(self):
        old = session("a", "Old", tool="codex", background=False)
        new = session("b", "New", tool="codex", background=False)
        w = self.watcher(old)
        p = pane("w1:p1", "codex", "Old | app", bg_label="֎ Old") | {"agent_session": {"value": "a"}}
        snap = snapshot(p)
        tab = snap["tabs"][0]
        tab["label"] = p["tokens"]["bg_label"]
        self.assertEqual(self.tick(w, snap), [])
        p["agent_session"]["value"] = "b"
        tab["label"] = "1"
        for thread, name in ((old, "֎ codex"), (new, "֎ New")):
            w.found["codex"] = [thread]
            with mock.patch.object(panel.herdr, "set_tokens") as tokens:
                self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": name})])
                tokens.assert_any_call(p["pane_id"], {"bg_label": name})
            tab["label"] = p["tokens"]["bg_label"] = name
            self.assertEqual(self.tick(w, snap), [])

    def test_default_tab_labels_follow_position_in_each_workspace(self):
        w = self.watcher(session("a", "One"), session("b", "Two"))
        snap = snapshot(pane("w1:p7", title="One"), pane("w2:p3", agent=None),
                        pane("w2:p9", title="Two", bg_label="Old"))
        snap["tabs"][2]["label"] = "2"  # second tab, even though its permanent number is 9
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t7", "label": "✻ One"}),
                                              ("tab.rename", {"tab_id": "w2:t9", "label": "✻ Two"})])

    def test_leave_custom_and_shared_tabs_alone(self):
        w = self.watcher(session("a", "Work"))
        snap = snapshot(pane("w1:p1", title="Work", bg_label="Old"))
        for label, count in (("2026", 1), ("mine", 1), ("1", 2)):
            snap["tabs"][0].update(label=label, pane_count=count)
            self.assertEqual(self.tick(w, snap), [])

    def test_default_tab_identifies_the_agent_even_before_its_session_id(self):
        w = self.watcher()
        p = pane("w1:p1", "pi", "changing title")
        self.assertEqual(self.tick(w, snapshot(p)), [("tab.rename", {"tab_id": "w1:t1", "label": "π pi"})])
        p["agent_session"] = {"value": "a"}
        self.assertEqual(self.tick(w, snapshot(p)), [("tab.rename", {"tab_id": "w1:t1", "label": "π pi"})])
        self.assertEqual(self.tick(w, snapshot(pane("w1:p1", agent=None))), [])

    def test_tab_follows_the_icon_setting_without_changing_the_session_name(self):
        w = self.watcher(session("a", "Plan"))
        p = pane("w1:p1", title="Plan", bg_label="Plan")
        snap = snapshot(p)
        tab = snap["tabs"][0]
        tab["label"] = "Plan"
        for logos, label in ((False, "✻ Plan"), (True, panel.LOGO["claude"] + " Plan"), (False, "✻ Plan")):
            with store.edit("options") as options:
                options["logos"] = logos
            self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": label})])
            tab["label"] = p["tokens"]["bg_label"] = label
            self.assertEqual(self.tick(w, snap), [])
        self.assertEqual(w.sessions[0]["name"], "Plan")

    def test_pin_tracks_the_session_across_states_and_tools(self):
        w = self.watcher(session("a", "Plan"), session("a", "Review", tool="codex"))
        with store.edit("pins") as pins:
            pins["claude:a"] = True
        p = pane("w1:p1", title="Plan", bg_title="Plan")
        snap = snapshot(p)
        tab = snap["tabs"][0]
        for status, icon in panel.ICON.items():
            p["agent_status"] = status
            with mock.patch.object(panel.herdr, "set_tokens") as tokens:
                calls = self.tick(w, snap)
            row = tokens.call_args_list[0].args[1]["bg_title"]
            self.assertIn(f"1 {icon} ✻ ⭐ Plan", row)
            if tab["label"] == "1":
                self.assertEqual(calls, [("tab.rename", {"tab_id": "w1:t1", "label": "⭐ ✻ Plan"})])
                tab["label"] = p["tokens"]["bg_label"] = "⭐ ✻ Plan"
            else:
                self.assertEqual(calls, [])
        p["agent"] = None
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": "Plan"})])
        p.update(agent="codex", terminal_title_stripped="Review | app")
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": "֎ Review"})])
        self.assertLessEqual(text.width(panel.tab_label("codex", "长" * 30, panel.LOGO, True)), 24)

    def test_tab_icon_fits_with_a_long_alias_and_appears_once(self):
        w = self.watcher(session("a", "Plan"))
        alias = "✻ " + "测试" * 10
        store.set_alias("claude:a", alias)
        calls = self.tick(w, snapshot(pane("w1:p1", title="Plan")))
        self.assertEqual(calls, [("tab.rename", {"tab_id": "w1:t1", "label": "✻ " + "测试" * 5 + "…"})])
        self.assertEqual(store.load("aliases"), {"claude:a": alias})

    def test_tab_icon_changes_with_the_agent_and_leaves_with_it(self):
        w = self.watcher(session("b", "Review", tool="codex"))
        p = pane("w1:p1", "codex", "Review | app", bg_label="✻ Plan", bg_title="Plan")
        snap = snapshot(p)
        tab = snap["tabs"][0]
        tab["label"] = "✻ Plan"
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": "֎ Review"})])
        tab["label"] = p["tokens"]["bg_label"] = "֎ Review"
        w.running[p["pane_id"]] = sources.process_ref(p, [{"name": "zsh"}], [], None)
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": "Review"})])
        p["agent"] = None
        self.assertEqual(self.tick(w, snap), [("tab.rename", {"tab_id": "w1:t1", "label": "Review"})])
        tab["label"] = "my terminal"
        self.assertEqual(self.tick(w, snap), [])
        tab["label"] = p["tokens"]["bg_label"] = "π pi"
        del p["tokens"]["bg_title"]  # a tab created just before the new client starts
        self.assertEqual(self.tick(w, snap), [])

    def test_alias_reaches_the_tab_of_any_agent_but_not_a_tab_you_named(self):
        w = self.watcher()
        store.set_alias("pi:terminal:termw1:p1", "Scratch")
        for have, label, renamed in (("pi", "pi", True), ("1", None, True),
                                     ("42", None, False), ("mine", None, False)):
            p = pane("w1:p1", "pi", "changing title", **({"bg_label": label} if label else {}))
            snap = snapshot(p) | {"layouts": []}
            snap["tabs"][0]["label"] = have
            calls = [p for m, p in self.tick(w, snap) if m == "tab.rename"]
            self.assertEqual([c["label"] for c in calls], ["π Scratch"] if renamed else [], have)


if __name__ == "__main__":
    unittest.main()
