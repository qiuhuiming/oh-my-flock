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
import sources
import store
import text
from panel import arrange, build, headings, mark, pane_sessions, rows, wanted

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
            "tabs": [{"tab_id": p["tab_id"], "number": int(p["tab_id"].split(":t")[1]), "label": "1",
                      "pane_count": 1} for p in panes]}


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

    def test_title_outranks_the_recorded_id(self):
        # `claude agents` was started for one session and now shows another.
        p = pane("w1:p1", title="B") | {"agent_session": {"value": "a"}}
        self.assertEqual(pane_sessions([p], [session("a", "A"), session("b", "B")], {}), {"w1:p1": "b"})

    def test_same_title_is_settled_by_id_then_folder(self):
        a, b = session("a", "X", "/one"), session("b", "X", "/two")
        with_id = pane("w1:p1", title="X", cwd="/one") | {"agent_session": {"value": "b"}}
        by_folder = pane("w1:p2", title="X", cwd="/one")
        unsure = pane("w1:p3", title="X", cwd="/three")
        self.assertEqual(pane_sessions([with_id, by_folder, unsure], [a, b], {}), {"w1:p1": "b", "w1:p2": "a"})

    def test_codex_title_needs_the_same_folder(self):
        s = session("a", "Update docs", "/code/app", tool="codex")
        yes = pane("w1:p1", "codex", "Update docs | app")
        no = pane("w1:p2", "codex", "Update docs | other", cwd="/code/other")
        self.assertEqual(pane_sessions([yes, no], [s], {}), {"w1:p1": "a"})

    def test_process_is_the_last_resort(self):
        self.assertEqual(pane_sessions([pane("w1:p1", title="?")], [session("a", "A")], {"w1:p1": "a"}), {"w1:p1": "a"})


    def test_pane_with_only_a_shell_left_holds_no_session(self):
        # herdr may still call it "claude" and its title may still name the session.
        quit_, place = pane("w1:p1", title="Fix login", status="unknown"), pane("w1:p2", "claude-bg", bg_sid="a")
        entries, out = shown(quit_, place, sessions=[session("a", "Fix login")], running={"w1:p1": ""})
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
        self.check(False, s, hidden={"a": mark(s)})
        self.check(True, s | {"ended": "t2"}, hidden={"a": mark(s)})
        self.check(True, s | {"state": "blocked"}, hidden={"a": mark(s)})

    def test_original_of_a_moved_session_is_left_out(self):
        old = session("a", state="done", updated=NOW - 500)
        new = session("b", state="working", parent="a", started=NOW - 520)
        self.check(False, old, [old, new])
        used_since = old | {"updated": NOW - 100}
        self.check(True, used_since, [used_since, new])


class Rows(unittest.TestCase):
    def text(self, entries, tree=True):
        return rows(entries, tree, panel.SYMBOL)

    def test_tree(self):
        entries, _ = shown(
            pane("w1:p1", title="Fix login", status="done"), pane("w1:p2", "codex", bg_sid="b"),
            sessions=[session("a", "Fix login"), session("b", "Docs", state="blocked", note="Push it?", tool="codex")])
        r = self.text(entries)
        self.assertEqual(r["w1:p1"]["bg_group"], "▾ app  ✻1 ֎1")
        self.assertEqual(r["w1:p1"]["bg_title"], "├ 1 ✓ Fix login")
        self.assertEqual(r["w1:p1"]["bg_meta"], "│     ✻ claude /code/app")
        self.assertIsNone(r["w1:p1"]["bg_ask"])
        self.assertIsNone(r["w1:p2"]["bg_group"])
        self.assertEqual(r["w1:p2"]["bg_title"], "\u2800\u2800└ 2 ▲ Docs")
        self.assertTrue(r["w1:p2"]["bg_ask"].endswith("     Push it?"))

    def test_worktree_belongs_to_its_repository(self):
        entries, _ = shown(pane("w1:p1", title="A"), pane("w2:p1", title="C"), pane("w3:p1", title="B"), sessions=[
            session("a", "A", "/code/app"), session("b", "B", "/code/app/.claude/worktrees/x"), session("c", "C", "/code/z")])
        self.assertEqual([e["title"] for e in entries], ["A", "B", "C"])

    def test_same_folder_name_gets_its_parent(self):
        entries, _ = shown(pane("w1:p1", title="A"), pane("w2:p1", title="B"),
                           sessions=[session("a", "A", "/one/app"), session("b", "B", "/two/app")])
        self.assertEqual(list(headings(entries, panel.SYMBOL).values()), ["▾ one/app  ✻1", "▾ two/app  ✻1"])

    def test_flat_puts_what_needs_you_first(self):
        entries, _ = shown(pane("w1:p1", title="A"), pane("w1:p2", title="B", status="working"), pane("w1:p3", title="C"),
                           sessions=[session("a", "A"), session("b", "B", state="working"), session("c", "C", state="blocked")], tree=False)
        self.assertEqual([e["title"] for e in entries], ["C", "B", "A"])
        self.assertEqual(self.text(entries, False)["w1:p3"]["bg_title"], "1 ▲ C")

    def test_cursor_replaces_the_number(self):
        entries, _ = shown(pane("w1:p1", title="A", bg_cur="1"), sessions=[session("a", "A")])
        self.assertEqual(self.text(entries)["w1:p1"]["bg_title"], "└ ▶ ○ A")

    def test_panel_pages_so_the_cursor_is_in_sight(self):
        panes = [pane(f"w1:p{n}", title=f"S{n}") for n in range(1, 10)]
        found = [session(f"s{n}", f"S{n}", state="blocked" if n == 2 else "idle", note="Why?") for n in range(1, 10)]
        entries, _ = shown(*panes, sessions=found)
        self.assertEqual(panel.page(entries, True, 8), range(0, 9))  # the keys are off: herdr scrolls
        for cursor, expected in ((0, range(0, 3)), (2, range(0, 3)), (3, range(3, 6)), (6, range(6, 9))):
            now = [e | {"cursor": n == cursor} for n, e in enumerate(entries)]
            self.assertEqual(panel.page(now, True, 8), expected, cursor)
        self.assertEqual(panel.page(now, True, 99), range(0, 9))
        self.assertEqual(panel.page(now, True, 14), range(3, 9))  # the last screenful is full
        text = rows(now, True, panel.SYMBOL, range(6, 9))
        self.assertEqual(text["w1:p1"], {"bg_hide": "1"})
        self.assertEqual((text["w1:p7"]["bg_group"], text["w1:p7"]["bg_title"]), ("▾ app  ✻9", "├ ▶ ○ S7"))

    def test_placeholder_name_is_still_claude(self):
        entries, _ = shown(pane("w1:p1", "claude-bg", bg_sid="a"), pane("w1:p2", "codex-bg", "Docs | app"),
                           sessions=[session("a", "A"), session("b", "Docs", tool="codex")])
        self.assertEqual([(e["tool"], e["title"]) for e in entries], [("claude", "A"), ("codex", "Docs")])

    def test_tokens_fit_herdrs_limit(self):
        entries, _ = shown(pane("w1:p1", bg_sid="a"), sessions=[session("a", "长" * 90, state="blocked", note="问" * 200)])
        self.assertTrue(all(len(v) <= 80 for v in self.text(entries)["w1:p1"].values() if v))

    def test_alias_and_hidden_pane(self):
        pi = pane("w1:p1", "pi", "pi")
        entries, _ = shown(pi, names={"termw1:p1": "Scratch"})
        self.assertEqual((entries[0]["title"], entries[0]["native"]), ("Scratch", "pi"))
        self.assertEqual(shown(pi, hidden={"termw1:p1": entries[0]["mark"]}), ([], ["w1:p1"]))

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
        self.assertIsNone(sources.refusal("archive", session("a")))
        self.assertIn("no permanent delete", sources.refusal("delete", session("a")))
        self.assertIsNone(sources.refusal("delete", session("a", tool="codex")))
        self.assertIn("open in a terminal", sources.refusal("archive", session("a", background=False)))
        self.assertIn("Close its tab", sources.refusal("archive", {"tool": "pi"}))

    def test_archive_never_forces(self):
        done = mock.Mock(returncode=1, stderr="uncommitted changes", stdout="")
        with mock.patch.object(sources.subprocess, "run", return_value=done) as run:
            with self.assertRaisesRegex(RuntimeError, "uncommitted changes"):
                sources.remove("archive", session("abcdefgh-1"))
        self.assertEqual(run.call_args[0][0], ["claude", "rm", "abcdefgh"])


class Store(unittest.TestCase):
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
        self.assertEqual(got, ["up", "1", "enter", "backspace", "中", ("paste", "r\nd"), "other", "q", "esc"])
        self.assertIsNone(t.key(0))


class Cursor(unittest.TestCase):
    def test_panel_marks_the_session_that_the_keys_act_on(self):
        """Also after the selected session has left the list, which is what hiding it does."""
        marks, hidden = {}, {}
        found = [session("a", "A"), session("b", "B", state="blocked")]
        panes = [pane("w1:p1", title="A"), pane("w1:p2", title="B")]

        def set_tokens(pane_id, tokens, source="", **_):
            if "bg_cur" in tokens:
                marks[pane_id] = tokens["bg_cur"]

        def refresh(sessions, running):
            snap = snapshot(*(p | {"tokens": {"bg_cur": "1"} if marks.get(p["pane_id"]) else {}} for p in panes))
            return snap, *build(snap, found, {}, {}, hidden, True)

        with tempfile.TemporaryDirectory() as d, mock.patch.object(store, "STATE", Path(d)), \
                mock.patch.object(card.herdr, "set_tokens", set_tokens), \
                mock.patch.object(card.panel, "refresh", refresh), \
                mock.patch.object(card.panel, "server_file", lambda kind: Path(d) / "s.json"):
            (Path(d) / "s.json").write_text(json.dumps({"sessions": [], "running": {}, "errors": {}}))
            c = card.Card("bar", "")
            c.load()
            for key, picked, marked in (("1", "a", "w1:p1"), ("down", "b", "w1:p2"), ("up", "a", "w1:p1"), (" ", "b", "w1:p2")):
                c.press(key)
                hidden.update(store.load("hidden"))
                self.assertEqual((c.picked, [p for p, on in marks.items() if on]), (picked, [marked]), key)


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
        w.found["claude"] = [s | {"updated": time.time()} for s in sessions]
        return w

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
        self.assertEqual(store.load("hidden"), {"a": mark(s)})

    def test_archiving_closes_the_tab_without_hiding_the_session(self):
        # Else the session would stay out of the panel after you restore it.
        w, other = self.watcher(session("a")), pane("w1:p2", agent=None)
        self.tick(w, snapshot(pane("w1:p1", "claude-bg", bg_sid="a"), other) | {"layouts": []})
        gone = pane("w1:p1", "claude-bg", bg_sid="a", bg_gone="1") | {"focused": True}
        calls = self.tick(w, snapshot(gone, other) | {"layouts": []})
        self.assertIn(("pane.close", {"pane_id": "w1:p1"}), calls)
        self.tick(w, snapshot(other) | {"layouts": []})
        self.assertEqual(store.load("hidden"), {})

    def test_alias_reaches_the_tab_of_any_agent_but_not_a_tab_you_named(self):
        w = self.watcher()
        store.set_alias("termw1:p1", "Scratch")
        for have, label, renamed in (("pi", "pi", True), ("1", None, True), ("mine", None, False)):
            p = pane("w1:p1", "pi", "changing title", **({"bg_label": label} if label else {}))
            snap = snapshot(p) | {"layouts": []}
            snap["tabs"][0]["label"] = have
            calls = [p for m, p in self.tick(w, snap) if m == "tab.rename"]
            self.assertEqual([c["label"] for c in calls], ["Scratch"] if renamed else [], have)


class Confirm(unittest.TestCase):
    """What x and d do, without a herdr."""

    def card(self):
        c = card.Card("bar", "")
        c.entries = [panel.entry(None, session("a", "Fix login"), {})]
        c.picked, c.remove = "a", mock.Mock()
        return c

    def test_only_y_confirms(self):
        for key, calls in (("n", 0), ("enter", 0), ("x", 0), (("paste", "y"), 0), ("y", 1)):
            c = self.card()
            c.press("x")
            self.assertEqual(c.ask[0], "confirm")
            c.press(key)
            self.assertEqual(c.remove.call_count, calls, key)

    def test_a_failed_archive_keeps_the_bar_open(self):
        c = self.card()
        c.remove = card.Card.remove.__get__(c)
        with mock.patch.object(sources, "remove", side_effect=RuntimeError("uncommitted changes")):
            for key in ("x", "y", "esc"):
                c.press(key)
            while c.results.empty():
                time.sleep(0.01)
        self.assertEqual((c.close, c.removing), (True, 1))  # still waiting for the answer
        c.take_results()
        self.assertEqual((c.close, c.removing), (False, 0))
        self.assertIn("uncommitted changes", c.note[0])

    def test_confirms_what_was_asked_about(self):
        c = self.card()
        c.press("x")
        other = panel.entry(None, session("b", "Other"), {})
        c.entries, c.picked = [other], "b"  # the list changed while the question was open
        c.press("y")
        self.assertEqual(c.remove.call_args[0][1]["key"], "a")


if __name__ == "__main__":
    unittest.main()
