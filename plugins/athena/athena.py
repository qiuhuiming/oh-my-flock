#!/usr/bin/env python3
"""Athena, a decision inbox for the agents in one Herdr server."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from watcher import INTRO, Watcher, herdr, native

HERE = Path(__file__).resolve()
STATE = Path.home() / ".local/state/herdr/plugins/local.athena"
SOCKET = str(STATE / "inbox.sock")


def owner():
    if os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_SOCKET_PATH"):
        raise ValueError("Run athena start in a fresh shell inside Herdr.")
    pane = os.environ.get("HERDR_PANE_ID")
    return next((p for p in herdr.snapshot()["panes"] if p["pane_id"] == pane), None)


def serve(server, watcher, parent):
    inode = herdr.server_id()
    server.settimeout(1)
    while not watcher.stopped and (not parent or os.getppid() == parent):
        if herdr.server_id() != inode:
            break
        snap = herdr.snapshot()
        watcher.refresh(snap)
        if watcher.stopped:
            break
        watcher.notify(snap)
        try:
            conn, _ = server.accept()
        except socket.timeout:
            continue
        with conn:
            conn.settimeout(5)
            try:
                with conn.makefile("rb") as f:
                    request = json.loads(f.readline(16384))
                response = {"result": watcher.query(request)}
            except (OSError, ValueError, KeyError, TypeError, AttributeError, herdr.HerdrError) as e:
                response = {"error": str(e)}
            try:
                conn.sendall(json.dumps(response, ensure_ascii=False).encode())
            except OSError:
                pass


def run(args):
    pane = owner()
    if not pane:
        raise ValueError("Herdr could not identify this pane")
    launch = args.cmd == "start"
    if launch and pane.get("agent"):
        raise ValueError("Use a fresh shell to start Athena, or register this agent")
    if not launch and pane.get("agent") not in ("codex", "claude"):
        raise ValueError("Register inside a running Codex or Claude Code pane")
    if not launch and args.wake and not native(pane):
        raise ValueError("No native session identity for wake-ups. Use athena start --wake in a new shell.")
    if launch and not shutil.which(args.agent):
        raise ValueError(f"{args.agent} is not installed")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    # The lock and bound listener pass to the watcher before the foreground agent starts.
    with (STATE / "watch.lock").open("w") as lock, socket.socket(socket.AF_UNIX) as server:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Athena is already running. Check athena status.") from None
        Path(SOCKET).unlink(missing_ok=True)
        server.bind(SOCKET)
        server.listen()
        proc = [sys.executable, str(HERE), "_watch", str(server.fileno()), str(lock.fileno()),
                str(os.getpid() if launch else 0), json.dumps([pane["terminal_id"], args.wake])]
        subprocess.Popen(proc, pass_fds=(server.fileno(), lock.fileno()), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if launch:
        skill = HERE.parents[2] / "skills/athena/SKILL.md"
        prompt = f"{INTRO} Read {skill} and review your inbox now."
        if args.agent == "codex":
            prompt += " Use the Athena MCP tool (action=inbox), never the shell CLI for Athena."
            options = ["--sandbox", "read-only", "-c", mcp_config()]
        else:
            options = ["--permission-mode", "plan"]
        os.execvp(args.agent, [args.agent, *options, prompt])
    return {"secretary": pane["pane_id"], "wake": args.wake}


def watch():
    fd, lock, parent, options = sys.argv[2:]
    terminal, wake = json.loads(options)
    with os.fdopen(int(lock), "w"), socket.socket(fileno=int(fd)) as server:
        try:
            pane = owner()
            if not pane or pane["terminal_id"] != terminal:
                return
            serve(server, Watcher(pane, wake, bool(int(parent))), int(parent))
        except Exception as exc:
            (STATE / "last-error.txt").write_text(type(exc).__name__ + "\n")
            raise
        finally:
            Path(SOCKET).unlink(missing_ok=True)


def request(payload):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(60)
        try:
            sock.connect(SOCKET)
        except (FileNotFoundError, ConnectionRefusedError):
            raise ValueError("No Athena watcher. Run athena start in a new Herdr pane, or try athena demo.") from None
        sock.sendall(json.dumps(payload).encode() + b"\n")
        with sock.makefile("rb") as f:
            response = json.load(f)
        if "error" in response:
            raise ValueError(response["error"])
        return response["result"]


def mcp_config():
    # Scope this stdio integration to the launched Codex. Its shell remains read-only.
    command = json.dumps(sys.executable, ensure_ascii=False)
    args = json.dumps([str(HERE), "_mcp"], ensure_ascii=False)
    return f"mcp_servers.athena={{command={command},args={args},enabled=true,required=true}}"


TOOL = {
    "name": "athena",
    "description": "Review the local Herdr secretary inbox. Read worker evidence, never issue commands to workers. "
                   "Use id for a pane/session, term for search, ids for ack of reviewed events only.",
    "inputSchema": {"type": "object", "required": ["action"], "additionalProperties": False,
                    "properties": {
                        "action": {"type": "string", "enum": ["status", "list", "inbox", "get", "read", "search", "ack"]},
                        "id": {"type": "string"},
                        "turns": {"type": "integer", "minimum": 1, "maximum": 20},
                        "screen": {"type": "boolean"},
                        "term": {"type": "string"},
                        "ids": {"type": "array", "items": {"type": "integer"}}}}
}


def mcp_call(params):
    try:
        if params["name"] != TOOL["name"]:
            raise ValueError("unknown tool")
        args = params["arguments"]
        cmd = args["action"]
        if cmd not in TOOL["inputSchema"]["properties"]["action"]["enum"]:
            raise ValueError("unsupported action")
        payload = {"cmd": cmd}
        if cmd in ("get", "read"):
            payload["id"] = str(args["id"])
        if cmd == "read":
            payload.update(turns=max(1, min(20, int(args.get("turns", 2)))), screen=args.get("screen") is True)
        elif cmd == "search":
            payload["term"] = str(args["term"])
        elif cmd == "ack":
            if not isinstance(args["ids"], list) or not all(type(x) is int for x in args["ids"]):
                raise ValueError("ids must be a list of integers")
            payload["ids"] = args["ids"]
        text = json.dumps(request(payload), ensure_ascii=False)
        return {"content": [{"type": "text", "text": text}]}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}


def mcp():
    """Minimal line-delimited MCP stdio server. No arbitrary CLI forwarding."""
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        method = msg.get("method")
        if method == "initialize":
            reply["result"] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "athena", "version": "0.1.1"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [TOOL]}
        elif method == "tools/call":
            reply["result"] = mcp_call(msg.get("params", {}))
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


def demo():
    # Entirely synthetic. Never call Herdr or read personal session directories.
    import context
    with tempfile.TemporaryDirectory() as d:
        context.CODEX_HOME = Path(d)
        path = Path(d) / "sessions/2026/01/01"
        path.mkdir(parents=True)
        items = [("user", "把导出功能加到报表里。"), ("assistant", "首版只做 CSV，还是同时支持 Excel？")]
        with (path / "rollout-demo-abc.jsonl").open("w") as f:
            for role, text in items:
                print(json.dumps({"type": "response_item", "payload": {
                    "type": "message", "role": role, "content": [{"type": "text", "text": text}]}}), file=f)
        me = {"terminal_id": "t1", "pane_id": "w1:p1", "agent": "codex", "agent_status": "idle"}
        worker = dict(me, terminal_id="t2", pane_id="w2:p1", agent_session={"value": "abc"},
                      agent_status="done", label="报表导出")
        busy = dict(me, terminal_id="t3", pane_id="w3:p1", agent="claude", agent_status="working")
        w = Watcher(me, False)
        w.refresh({"panes": [me, worker, busy]})
        return {"demo": True, "agents": w.query({"cmd": "list"}), "inbox": w.query({"cmd": "inbox"}),
                "context": w.query({"cmd": "read", "id": "abc", "turns": 1, "screen": False})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("start", "register"):
        p = sub.add_parser(name)
        if name == "start":
            p.add_argument("agent", nargs="?", choices=["codex", "claude"], default="codex")
        p.add_argument("--wake", action="store_true", help="auto-prompt the unfocused secretary. Clear drafts first")
    for name in ("list", "inbox", "status", "stop", "demo"):
        sub.add_parser(name)
    sub.add_parser("get").add_argument("id")
    read = sub.add_parser("read")
    read.add_argument("id")
    group = read.add_mutually_exclusive_group()
    group.add_argument("--turns", type=int, default=5)
    group.add_argument("--all", action="store_true")
    group.add_argument("--screen", action="store_true")
    diff = sub.add_parser("diff")
    diff.add_argument("id")
    diff.add_argument("--reader", default=os.getenv("CODEX_THREAD_ID") or os.getenv("HERDR_PANE_ID") or "default")
    sub.add_parser("ack").add_argument("ids", nargs="+", type=int)
    sub.add_parser("search").add_argument("term")
    parser.add_argument("--json", action="store_true", help="compact JSON (default is pretty JSON)")
    for p in sub.choices.values():
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cmd == "read":
        if args.turns < 1:
            parser.error("--turns must be positive")
        if args.all:
            args.turns = None
    if args.cmd in ("start", "register"):
        result = run(args)
    elif args.cmd == "demo":
        result = demo()
    else:
        result = request(vars(args))
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))


if __name__ == "__main__":
    if sys.argv[1:2] == ["_mcp"]:
        mcp()
    elif sys.argv[1:2] == ["_watch"]:
        watch()
    else:
        try:
            main()
        except (ValueError, OSError, herdr.HerdrError) as e:
            sys.exit(f"athena: {e}")
