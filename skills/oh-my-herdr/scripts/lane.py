#!/usr/bin/env python3
"""oh-my-herdr lane helper: runs, lanes, launchers, heartbeats and pings.

Orchestrator commands:
  lane.py new-run <slug> [--repo DIR] [--cap N]           -> prints RUN_DIR
  lane.py add <RUN_DIR> <lane> --harness claude|codex|gemini --kind KIND --cwd DIR
              [--model M] [--interactive|--headless] [--add-dir D]... [--bypass]
                                                          -> prints LANE_DIR
  (write <LANE_DIR>/task.md, then)
  lane.py launch <RUN_DIR> <lane>                         -> opens a herdr workspace
  lane.py status <RUN_DIR> [--stale-min N] [--json]
  lane.py close <RUN_DIR> [<lane>]

Worker commands (embedded in every brief):
  lane.py beat <LANE_DIR> "<step>"
  lane.py done <LANE_DIR> [--state done|blocked|failed] [--note TEXT]

Launcher-only:
  lane.py finish <LANE_DIR> --rc N
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

STATE_ROOT = Path(os.environ.get("OH_MY_HERDR_STATE", "~/.local/state/oh-my-herdr")).expanduser()
SCRIPT = Path(__file__).resolve()
SKILL_DIR = SCRIPT.parent.parent
HARNESSES = ("claude", "codex", "gemini")
KINDS = ("impl", "integrate", "review", "consult", "research", "test")
READ_ONLY_KINDS = ("review", "consult", "research")
TERMINAL = ("done", "blocked", "failed", "closed")
LIVE = ("launched", "running")
PING_TRIES, PING_WAIT_S = 5, 3


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def die(msg: str, code: int = 2) -> None:
    print(f"lane.py: {msg}", file=sys.stderr)
    sys.exit(code)


def read_json(p: Path) -> dict:
    return json.loads(p.read_text()) if p.exists() else {}


def write_json(p: Path, data: dict) -> None:
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(p)


def herdr(*args: str) -> tuple[int, dict, str]:
    """Run a herdr command. Returns (exit code, .result object, error text)."""
    try:
        r = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, {}, str(e)
    try:
        result = json.loads(r.stdout).get("result", {}) if r.stdout.strip() else {}
    except (ValueError, AttributeError):
        result = {}
    return r.returncode, result, (r.stderr.strip() or r.stdout.strip()) if r.returncode else ""


def run_of(lane_dir: Path) -> tuple[Path, dict, dict]:
    run_dir = lane_dir.parent
    run = read_json(run_dir / "run.json")
    lane = read_json(lane_dir / "lane.json")
    if not run or not lane:
        die(f"{lane_dir} is not a lane directory")
    return run_dir, run, lane


def set_status(lane_dir: Path, **fields) -> dict:
    st = read_json(lane_dir / "status.json")
    st.update(fields)
    st["updated_at"] = now()
    write_json(lane_dir / "status.json", st)
    return st


def ping(lane_dir: Path, state: str, note: str) -> None:
    _, run, lane = run_of(lane_dir)
    target = run.get("orchestrator_pane")
    if not target:
        print("lane.py: no orchestrator pane recorded; skipping ping", file=sys.stderr)
        return
    who = f"{run['run_id']}/{lane['lane']}"
    text = (f"[oh-my-herdr] {who} {state}: {' '.join(note.split()) or '-'} | "
            f"result: {lane_dir / 'result.md'} | status: {lane_dir / 'status.json'}")
    # `agent prompt` refuses, before typing anything, when the pane holds no agent or the
    # agent sits at a dialog. Only the dialog case is worth retrying: any other error may
    # come after the text was sent, and a retry would ping twice.
    for attempt in range(PING_TRIES):
        rc, _, err = herdr("agent", "prompt", target, text)
        if rc == 0 or "agent_blocked" not in err:
            break
        if attempt < PING_TRIES - 1:
            time.sleep(PING_WAIT_S)
    set_status(lane_dir, ping_rc=rc, ping_error=err or None)
    if rc != 0:
        print(f"lane.py: ping failed ({rc}): {err}", file=sys.stderr)
        herdr("notification", "show", f"oh-my-herdr: {who} {state}",
              "--body", "The orchestrator could not be pinged. Ask it to check the run.",
              "--sound", "request")


# ---------------------------------------------------------------- orchestrator


def cmd_new_run(a) -> None:
    slug = re.sub(r"[^a-z0-9-]+", "-", a.slug.lower()).strip("-") or "run"
    run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{slug}"
    run_dir = STATE_ROOT / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    repo = str(Path(a.repo).resolve()) if a.repo else str(Path.cwd())
    write_json(run_dir / "run.json", {
        "run_id": run_id,
        "created_at": now(),
        "repo": repo,
        "cap": a.cap,
        "orchestrator_pane": os.environ.get("HERDR_PANE_ID"),
        "orchestrator_workspace": os.environ.get("HERDR_WORKSPACE_ID"),
    })
    if os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID"):
        print("lane.py: warning: not inside herdr (HERDR_ENV/HERDR_PANE_ID unset); "
              "pings will be skipped", file=sys.stderr)
    print(run_dir)


def cmd_add(a) -> None:
    run_dir = Path(a.run_dir).expanduser().resolve()
    run = read_json(run_dir / "run.json") or die(f"{run_dir} has no run.json")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.lane):
        die("lane name must be lowercase letters, digits and dashes")
    if a.harness == "gemini" and a.kind not in READ_ONLY_KINDS:
        die("gemini is advisor-only: kind must be review, consult or research")
    if a.harness == "gemini" and a.interactive:
        die("gemini lanes are always headless")
    if a.kind == "integrate" and a.harness == "gemini":
        die("integration lanes must be claude or codex")
    headless = a.headless or (not a.interactive and a.kind in READ_ONLY_KINDS)
    if a.harness == "gemini":
        headless = True
    cwd = str(Path(a.cwd).expanduser().resolve())
    if not Path(cwd).is_dir():
        die(f"--cwd {cwd} does not exist")
    lane_dir = run_dir / a.lane
    if lane_dir.exists():
        die(f"lane {a.lane} already exists in {run_dir}")
    lane_dir.mkdir()
    write_json(lane_dir / "lane.json", {
        "lane": a.lane,
        "harness": a.harness,
        "kind": a.kind,
        "mode": "headless" if headless else "interactive",
        "cwd": cwd,
        "model": a.model,
        "add_dirs": [str(Path(d).expanduser().resolve()) for d in a.add_dir],
        "bypass": a.bypass,
        "repo": run["repo"],
    })
    write_json(lane_dir / "status.json", {"state": "pending", "step": "created"})
    print(lane_dir)


def render_brief(run: dict, lane: dict, lane_dir: Path) -> str:
    tpl = (SKILL_DIR / "references" / "brief-template.md").read_text()
    tpl = tpl.split("<!-- BRIEF-START -->", 1)[-1]
    headless = lane["mode"] == "headless"
    py = f"python3 {shlex.quote(str(SCRIPT))}"
    ld = shlex.quote(str(lane_dir))
    if headless:
        reporting = (
            "You run headless. Do NOT write result.md or call lane.py; your final response IS the\n"
            "result and the launcher saves it. Make the final response follow the result format below.")
    else:
        reporting = (
            f"1. Heartbeat at each major step (start, after each milestone, before long commands):\n"
            f"   `{py} beat {ld} \"<what you are doing>\"`\n"
            f"2. When finished, write `{lane_dir}/result.md` in the result format below.\n"
            f"3. Then signal the orchestrator, exactly once:\n"
            f"   `{py} done {ld} --state done --note \"<one line>\"`\n"
            f"   Use `--state blocked` if you cannot continue without a decision, and\n"
            f"   `--state failed` if the task cannot be done. Write result.md first either way.\n"
            f"4. After signalling, stop and wait. The orchestrator or the user may message you.")
    task = (lane_dir / "task.md").read_text().strip()
    subs = {
        "{{RUN_ID}}": run["run_id"],
        "{{LANE}}": lane["lane"],
        "{{KIND}}": lane["kind"],
        "{{HARNESS}}": lane["harness"],
        "{{MODE}}": lane["mode"],
        "{{CWD}}": lane["cwd"],
        "{{LANE_DIR}}": str(lane_dir),
        "{{REPORTING}}": reporting,
        "{{READ_ONLY}}": ("You are READ-ONLY: do not create, edit or delete files, and do not run "
                          "commands that change state." if lane["kind"] in READ_ONLY_KINDS else
                          f"Edit files ONLY under {lane['cwd']}."),
        "{{TASK}}": task,
    }
    for k, v in subs.items():
        tpl = tpl.replace(k, v)
    return tpl.strip() + "\n"


GEMINI_SUFFIX = ("\n\n---\nYou are being consulted by another AI agent. You may read files in the "
                 "workspace, but do not create, edit or run anything. Put your complete answer "
                 "directly in this response, as Markdown. Do not write it to a plan file or ask "
                 "for approval.")


def harness_cmd(lane: dict, lane_dir: Path) -> str:
    """Return the bash snippet that runs the harness. $PROMPT holds the brief."""
    h, mode, ro = lane["harness"], lane["mode"], lane["kind"] in READ_ONLY_KINDS
    model = lane.get("model")
    q = shlex.quote
    res = q(str(lane_dir / "result.md"))
    extra_dirs = [str(lane_dir), *lane.get("add_dirs", [])]
    if h == "claude":
        args = ["claude"]
        if lane["bypass"]:
            args += ["--dangerously-skip-permissions"]
        else:
            args += ["--permission-mode", "auto"]
        for d in extra_dirs:
            args += ["--add-dir", q(d)]
        if model:
            args += ["--model", q(model)]
        if mode == "headless":
            return " ".join(args + ["-p", '"$PROMPT"', "|", "tee", res]) + '\nrc=${PIPESTATUS[0]}'
        args += ["-n", q(f"{lane['lane']}")]
        return " ".join(args + ['"$PROMPT"']) + "\nrc=$?"
    if h == "codex":
        base = ["codex"] if mode == "interactive" else ["codex", "exec"]
        args = list(base)
        if lane["bypass"]:
            args += ["--dangerously-bypass-approvals-and-sandbox"]
        else:
            args += ["-s", "read-only" if ro else "workspace-write"]
            if mode == "interactive":
                args += ["-a", "on-request"]
            # herdr pings go over a unix socket; workspace-write blocks it without this.
            args += ["-c", "sandbox_workspace_write.network_access=true"]
        args += ["-C", q(lane["cwd"])]
        for d in extra_dirs:
            args += ["--add-dir", q(d)]
        if model:
            args += ["-m", q(model)]
        if mode == "headless":
            return " ".join(args + ["-o", res, '"$PROMPT"']) + "\nrc=$?"
        return " ".join(args + ['"$PROMPT"']) + "\nrc=$?"
    if h == "gemini":
        args = ["agy", "--mode", "plan", "--sandbox", "--output-format", "text"]
        for d in lane.get("add_dirs", []):
            args += ["--add-dir", q(d)]
        if model:
            args += ["--model", q(model)]
        return (f"PROMPT=\"$PROMPT\"{q(GEMINI_SUFFIX)}\n"
                + " ".join(args + ['-p="$PROMPT"', "|", "tee", res]) + '\nrc=${PIPESTATUS[0]}')
    die(f"unknown harness {h}")
    return ""


def write_launcher(run: dict, lane: dict, lane_dir: Path) -> Path:
    q = shlex.quote
    py = f"python3 {q(str(SCRIPT))}"
    body = f"""#!/usr/bin/env bash
# oh-my-herdr launcher for {run['run_id']}/{lane['lane']} ({lane['harness']}, {lane['mode']})
set -u
export EDITOR=true JJ_EDITOR=true GIT_EDITOR=true
export OH_MY_HERDR_LANE_DIR={q(str(lane_dir))}
cd {q(lane['cwd'])} || exit 1
PROMPT="$(cat {q(str(lane_dir / 'brief.md'))})"
{py} beat {q(str(lane_dir))} "launched" --state running >/dev/null
{harness_cmd(lane, lane_dir)}
{py} finish {q(str(lane_dir))} --rc "$rc"
echo
echo "[oh-my-herdr] lane {lane['lane']} exited rc=$rc. This shell stays open for inspection."
exec "${{SHELL:-/bin/zsh}}" -l
"""
    p = lane_dir / "launch.sh"
    p.write_text(body)
    p.chmod(0o755)
    return p


def lanes_of(run_dir: Path) -> list[Path]:
    return sorted(p for p in run_dir.iterdir() if (p / "lane.json").exists())


def cmd_launch(a) -> None:
    run_dir = Path(a.run_dir).expanduser().resolve()
    run = read_json(run_dir / "run.json") or die(f"{run_dir} has no run.json")
    lane_dir = run_dir / a.lane
    lane = read_json(lane_dir / "lane.json") or die(f"no lane {a.lane} in {run_dir}")
    st = read_json(lane_dir / "status.json")
    if st.get("state") != "pending" and not a.force:
        die(f"lane {a.lane} is {st.get('state')}, not pending (use --force to relaunch)")
    if not (lane_dir / "task.md").exists():
        die(f"write {lane_dir / 'task.md'} first")
    live = [p.name for p in lanes_of(run_dir)
            if read_json(p / "status.json").get("state") in LIVE and p.name != a.lane]
    if len(live) >= run.get("cap", 4):
        die(f"cap {run.get('cap', 4)} reached (live: {', '.join(live)}); finish or raise --cap")
    if os.environ.get("HERDR_ENV") != "1":
        die("not inside herdr (HERDR_ENV is not 1); launch from a herdr pane")
    old = lane_dir / "result.md"
    if old.exists():  # relaunch: a leftover result must not count as this attempt's
        old.replace(lane_dir / "result.prev.md")
    (lane_dir / "brief.md").write_text(render_brief(run, lane, lane_dir))
    launcher = write_launcher(run, lane, lane_dir)
    # Mark launched before the workspace exists, so the launcher's own "running" beat wins.
    set_status(lane_dir, state="launched", step="workspace created")
    label = f"{run['run_id'].split('-', 2)[-1]}/{lane['lane']}"
    rc, res, err = herdr("workspace", "create", "--cwd", lane["cwd"], "--label", label, "--no-focus")
    ws = res.get("workspace", {}).get("workspace_id")
    pane = res.get("root_pane", {}).get("pane_id")
    if rc != 0 or not ws or not pane:
        set_status(lane_dir, state="pending", step="workspace create failed")
        die(f"herdr workspace create failed: {err or res}", 1)
    # Record the IDs first, so a failed start still leaves a workspace we can find and close.
    lane.update(workspace=ws, pane=pane, label=label, launched_at=now())
    write_json(lane_dir / "lane.json", lane)
    rc, _, err = herdr("pane", "run", pane, shlex.quote(str(launcher)))
    if rc != 0:
        set_status(lane_dir, state="failed", step="launcher not started", note=err)
        die(f"herdr pane run failed in {pane}: {err}", 1)
    print(json.dumps({"lane": a.lane, "workspace": ws, "pane": pane,
                      "brief": str(lane_dir / "brief.md")}))


def live_agents() -> dict | None:
    """Map pane ID -> herdr agent status, or None when herdr can't be asked."""
    rc, res, _ = herdr("agent", "list")
    if rc != 0 or "agents" not in res:
        return None
    return {x["pane_id"]: x.get("agent_status", "unknown") for x in res["agents"]}


def attention(lane: dict, state: str | None, age: float | None, agent: str | None,
              known: bool, stale_min: float) -> str:
    """Why an interactive lane needs a look, or an empty string."""
    if state not in LIVE or lane.get("mode") != "interactive" or age is None:
        return ""
    if agent == "blocked":
        return "NEEDS-INPUT"
    # A minute of grace covers startup and the gap between the last turn and `done`.
    if known and age > 1:
        if agent is None:
            return "NO-AGENT"
        if agent in ("idle", "done"):
            return "IDLE-UNSIGNALLED"
    # Herdr saying "working" doesn't clear this: a looping agent is also working.
    return "STALE" if age > stale_min else ""


def age_min(ts: str | None) -> float | None:
    if not ts:
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds() / 60


def cmd_status(a) -> None:
    run_dir = Path(a.run_dir).expanduser().resolve()
    rows = []
    agents = live_agents()
    for p in lanes_of(run_dir):
        lane, st = read_json(p / "lane.json"), read_json(p / "status.json")
        age = age_min(st.get("updated_at"))
        agent = (agents or {}).get(lane.get("pane"))
        rows.append({
            "lane": lane["lane"], "harness": lane["harness"], "kind": lane["kind"],
            "mode": lane["mode"], "state": st.get("state"), "step": st.get("step"),
            "age_min": round(age, 1) if age is not None else None, "agent": agent,
            "attention": attention(lane, st.get("state"), age, agent, agents is not None, a.stale_min),
            "workspace": lane.get("workspace"), "pane": lane.get("pane"),
            "result": (p / "result.md").exists() and (p / "result.md").stat().st_size > 0,
            "ping_rc": st.get("ping_rc"),
        })
    if a.json:
        print(json.dumps(rows, indent=2))
        return
    hdr = f"{'lane':<14}{'harness':<8}{'kind':<10}{'mode':<12}{'state':<10}{'age':>7}  {'agent':<9}{'pane':<10}result  step"
    print(hdr)
    for r in rows:
        age = f"{r['age_min']}m" if r["age_min"] is not None else "-"
        flag = f"  <{r['attention']}>" if r["attention"] else ""
        print(f"{r['lane']:<14}{r['harness']:<8}{r['kind']:<10}{r['mode']:<12}{(r['state'] or '-'):<10}"
              f"{age:>7}  {(r['agent'] or '-'):<9}{(r['pane'] or '-'):<10}{'yes' if r['result'] else 'no':<8}"
              f"{(r['step'] or '')[:50]}{flag}")


def cmd_close(a) -> None:
    run_dir = Path(a.run_dir).expanduser().resolve()
    targets = [run_dir / a.lane] if a.lane else lanes_of(run_dir)
    for p in targets:
        lane = read_json(p / "lane.json")
        if not lane:
            die(f"no lane at {p}")
        ws = lane.get("workspace")
        if ws:
            # Only close what launch created: the label must still be ours.
            rc, res, err = herdr("workspace", "get", ws)
            if rc != 0 and "not_found" not in err:
                print(f"{lane['lane']}: not closed ({err})")
                continue
            if rc == 0:
                label = res.get("workspace", {}).get("label")
                if label != lane.get("label"):
                    print(f"{lane['lane']}: not closed ({ws} is now labelled {label!r})")
                    continue
                rc, _, err = herdr("workspace", "close", ws)
                if rc != 0:
                    print(f"{lane['lane']}: not closed ({err})")
                    continue
        print(f"{lane['lane']}: closed")
        set_status(p, state="closed")


# ---------------------------------------------------------------- worker


def cmd_beat(a) -> None:
    lane_dir = Path(a.lane_dir).expanduser().resolve()
    run_of(lane_dir)
    set_status(lane_dir, state=a.state, step=a.step)


def cmd_done(a) -> None:
    lane_dir = Path(a.lane_dir).expanduser().resolve()
    run_of(lane_dir)
    res = lane_dir / "result.md"
    if not res.exists() or res.stat().st_size == 0:
        print(f"lane.py: warning: {res} is missing or empty", file=sys.stderr)
    set_status(lane_dir, state=a.state, step="signalled", note=a.note)
    ping(lane_dir, a.state, a.note or "")
    print(f"signalled {a.state}")


def cmd_finish(a) -> None:
    lane_dir = Path(a.lane_dir).expanduser().resolve()
    _, _, lane = run_of(lane_dir)
    st = read_json(lane_dir / "status.json")
    if st.get("state") in TERMINAL:
        set_status(lane_dir, exit_rc=a.rc)
        return
    res = lane_dir / "result.md"
    ok = a.rc == 0 and res.exists() and res.stat().st_size > 0
    if lane["mode"] == "interactive" and ok is False and a.rc == 0:
        note = "harness exited without signalling done"
    else:
        note = f"harness exited rc={a.rc}"
    state = "done" if ok else "failed"
    set_status(lane_dir, state=state, step="exited", exit_rc=a.rc, note=note)
    ping(lane_dir, state, note)


def main() -> None:
    ap = argparse.ArgumentParser(prog="lane.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)

    p = sp.add_parser("new-run"); p.add_argument("slug"); p.add_argument("--repo")
    p.add_argument("--cap", type=int, default=4); p.set_defaults(f=cmd_new_run)

    p = sp.add_parser("add"); p.add_argument("run_dir"); p.add_argument("lane")
    p.add_argument("--harness", required=True, choices=HARNESSES)
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--cwd", required=True); p.add_argument("--model")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--interactive", action="store_true"); g.add_argument("--headless", action="store_true")
    p.add_argument("--add-dir", action="append", default=[])
    p.add_argument("--bypass", action="store_true",
                   help="skip permission prompts/sandbox; ONLY when the user explicitly asked")
    p.set_defaults(f=cmd_add)

    p = sp.add_parser("launch"); p.add_argument("run_dir"); p.add_argument("lane")
    p.add_argument("--force", action="store_true"); p.set_defaults(f=cmd_launch)

    p = sp.add_parser("status"); p.add_argument("run_dir")
    p.add_argument("--stale-min", type=float, default=10); p.add_argument("--json", action="store_true")
    p.set_defaults(f=cmd_status)

    p = sp.add_parser("close"); p.add_argument("run_dir"); p.add_argument("lane", nargs="?")
    p.set_defaults(f=cmd_close)

    p = sp.add_parser("beat"); p.add_argument("lane_dir"); p.add_argument("step")
    p.add_argument("--state", default="running", choices=("running",)); p.set_defaults(f=cmd_beat)

    p = sp.add_parser("done"); p.add_argument("lane_dir")
    p.add_argument("--state", default="done", choices=("done", "blocked", "failed"))
    p.add_argument("--note", default=""); p.set_defaults(f=cmd_done)

    p = sp.add_parser("finish"); p.add_argument("lane_dir"); p.add_argument("--rc", type=int, required=True)
    p.set_defaults(f=cmd_finish)

    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
