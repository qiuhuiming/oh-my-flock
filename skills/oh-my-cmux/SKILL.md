---
name: oh-my-cmux
description: >-
  Orchestrate multi-agent runs in cmux: split a task into lanes, launch claude,
  codex or gemini (agy) worker CLIs in their own cmux workspaces, collect results
  through lane files and `cmux agent message` pings, and hand integration to a
  dedicated lane. Only run this when the user explicitly invokes /oh-my-cmux or
  asks in so many words to orchestrate, fan out or launch other agents with cmux.
disable-model-invocation: true
argument-hint: "[task to orchestrate, optionally with lane/harness choices]"
---

# oh-my-cmux

You are the **orchestrator**. You plan lanes, launch worker agents in cmux, watch
them, and report. **You never edit code yourself.** Merging or integrating lane
work is always a separate claude or codex lane. This holds whichever harness you
run in: claude, codex or agy.

Everything goes through `scripts/lane.py`, next to this file. Call it as
`python3 ~/.agents/skills/oh-my-cmux/scripts/lane.py <cmd>`, shortened below to `lane.py`.

## 0. Preconditions

1. `cmux identify --json` must succeed. If you're not inside cmux, stop and say so.
2. You must be able to receive pings. Claude and agy get cmux hooks automatically.
   **codex** needs `cmux hooks codex install` once. Ask the user before running it,
   because it edits `~/.codex`. Without hooks, poll `lane.py status` instead of waiting.
3. Check the chosen harness CLIs exist (`which claude codex agy`).

## 1. Plan lanes and get approval (always)

Break the task into at most **4 concurrent lanes**. The user may raise the cap for a
run, which you pass as `new-run --cap N`. Lane kinds:

| kind | does | harnesses | default mode |
|---|---|---|---|
| `impl` | writes code in its own isolated checkout | claude, codex | interactive |
| `test` | writes or runs tests in its own checkout | claude, codex | interactive |
| `integrate` | merges lanes, resolves conflicts, runs full checks | claude, codex | interactive |
| `review` | reviews a diff or a lane's result | claude, codex, gemini | headless |
| `consult` | gives a second opinion on a plan or design | claude, codex, gemini | headless |
| `research` | reads code or docs and reports | claude, codex, gemini | headless |

**The user chooses the harness for every lane.** If they didn't name one, propose a
table (lane, kind, harness, scope, checks), mark your suggestions as such, and
**wait for approval before launching anything**. Never pass a model flag unless the
user named a model.

Gemini is advisor-only: it gets review, consult and research lanes, always headless, in agy
plan mode with `--sandbox`.

## 2. Isolate code lanes

Read-only lanes (review, consult, research) run in the shared checkout. Every other
lane gets its own checkout:

- **jj repo** (`jj --no-pager root` succeeds): use **oh-my-jj** `jj-planner`
  (`~/.agents/skills/oh-my-jj/references/planner-runbook.md` Phases 1–2) to build the
  skeleton DAG and create one jj workspace per lane under `<repo>/.worktrees/`
  (`mkdir -p <repo>/.worktrees` first, or `jj workspace add` fails).
  oh-my-jj owns the DAG, the workspaces and the megamerge. This skill only runs the agents.
- **plain git repo:** `git worktree add <repo>/.worktrees/<run>-<lane> -b omc/<run>/<lane>`.
- Never implement VCS logic beyond those two paths.

## 3. Create the run and its lanes

```bash
RUN=$(lane.py new-run <slug> --repo <repo-root>)          # ~/.local/state/oh-my-cmux/<run-id>
LANE=$(lane.py add "$RUN" <lane> --harness codex --kind impl --cwd <lane-checkout> \
        [--add-dir <repo>/.jj] [--model M] [--interactive|--headless])
# write "$LANE/task.md": goal, context, scope, checks (see references/brief-template.md)
lane.py launch "$RUN" <lane>
```

- `new-run` records your cmux surface, which is where pings go. Run it from your own
  terminal, not a subshell in another surface.
- `launch` renders `brief.md` (the self-contained worker contract plus your `task.md`),
  writes `launch.sh`, and opens **one cmux workspace per lane**, named `<slug>/<lane>`,
  without stealing focus. It prints the workspace and surface refs.
- codex code lanes in a jj repo need `--add-dir <repo>/.jj` (see `references/harness-codex.md`).
- `--bypass` (skip permissions/sandbox) **only** when the user explicitly asked for it in
  this run. By default workers use claude `--permission-mode auto`, codex
  `workspace-write` + `on-request`, and agy `plan --sandbox`.

Run layout (outside the repo, so jj never snapshots it):

```
~/.local/state/oh-my-cmux/<run-id>/
  run.json                 orchestrator surface, repo, cap
  <lane>/lane.json         harness, kind, mode, cwd, workspace/surface refs
  <lane>/task.md           written by you
  <lane>/brief.md          rendered contract the worker receives
  <lane>/launch.sh         generated launcher
  <lane>/status.json       state, step, updated_at (heartbeat), ping result
  <lane>/result.md         the lane's result
```

### First-launch trust prompts

A new lane directory can open on the harness's **folder-trust dialog** (Claude Code:
"Is this a project you trust?"; codex: "Trust this folder?", which applies to the repo
root). Right after launching, `cmux read-screen` each interactive lane once (no `--lines` for codex). If one
is at a trust prompt, **tell the user which workspace to answer it in. Never answer
trust prompts yourself.** Codex remembers trust per repo, so it asks once per repo;
claude may ask once per new workspace directory.

## 4. Wait for pings, don't poll

After launching, **end your turn**. Tell the user which lanes are running and where.
Each lane pings you with `cmux agent message`:
`[oh-my-cmux] <run>/<lane> <done|blocked|failed>: <note> | result: <path> | status: <path>`.

- Interactive workers ping through `lane.py done` after writing `result.md`.
- Every launcher also pings when the harness process exits, unless the worker already
  signalled. Headless lanes rely on this, and it's the backstop for crashes.

On each ping: read that lane's `result.md`, run `lane.py status "$RUN"`, then decide.
Possible next steps: launch the next lane, start a review lane over a finished `impl` lane,
message a worker, or report to the user.

## 5. Stale or stuck lanes

`lane.py status "$RUN"` flags interactive lanes whose heartbeat is older than
`--stale-min` (default 10) as **STALE**. When the user checks in or a lane looks stuck:

1. `cmux read-screen --workspace <ws> --surface <surface> --lines 40`. For codex,
   drop `--lines`: its full-screen TUI has no scrollback, so only the plain viewport
   read shows anything.
2. Diagnose it: a permission prompt, a question to the user, a loop, a crash.
3. Then **nudge** the worker (`cmux agent message <surface> "<instruction>"`) or **escalate**
   to the user, naming the pane that needs them.

**Never kill, respawn or relaunch a lane on your own.** A relaunch in a dirty checkout
breeds bad merges. Relaunch only on the user's say-so (`lane.py launch --force`).

## 6. Integrate

When every code lane is done (and reviewed, if the plan included reviews), add an
`integrate` lane (claude or codex). Its `task.md` points at the oh-my-jj megamerge
(planner-runbook Phase 4) or, for git, at merging the lane branches. It lists the checks
that must pass, such as the repo's own CI script, run from the repo root. You
read its result and report. Nobody pushes: give the user the push command.

## 7. Finish and clean up

- When a lane is done and you've read its result: `lane.py hibernate "$RUN" <lane>` for
  interactive lanes. The workspace and session stay and can be resumed with
  `cmux agent-hibernation wake <surface>`. **Known limitation:** cmux currently reports
  lanes started through `launch.sh` as `not_restorable`, so hibernate may decline. The lane
  then stays idle and open, which costs memory only. Headless lanes have already exited, and
  their workspace keeps a shell open for inspection.
- Remove a lane's jj workspace or git worktree **only after integration succeeded**:
  oh-my-jj teardown, or `git worktree remove`.
- Close workspaces (`lane.py close "$RUN" [lane]`) and delete the run directory only when
  the user says "clean up run X".

## Final report

A table of lanes (harness, kind, state, result headline). Then the integration result and
checks, open issues, and rollback (`jj op restore <START_OP>` from oh-my-jj, or the git
branch names). Last, the push command for the user to run.

## Hard rules

- You don't edit code. Integration is a lane.
- No launching before the user approves the lane table.
- Workers never push, deploy, place orders or send notifications. The brief enforces this,
  and so do you.
- No nested orchestration: workers never launch workers.
- One cmux workspace per lane, and `--focus false` always. Never steal the user's focus.
