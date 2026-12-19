---
name: oh-my-herdr
description: >-
  Orchestrate multi-agent runs in herdr: split a task into lanes, launch claude,
  codex or gemini (agy) worker CLIs in their own herdr workspaces, collect results
  through lane files and `herdr agent prompt` pings, and hand integration to a
  dedicated lane. Only run this when the user explicitly invokes /oh-my-herdr or
  asks in so many words to orchestrate, fan out or launch other agents with herdr.
disable-model-invocation: true
argument-hint: "[task to orchestrate, optionally with lane/harness choices]"
---

# oh-my-herdr

You are the **orchestrator**. You plan lanes, launch worker agents in herdr, watch
them, and report. **You never edit code yourself.** Merging or integrating lane
work is always a separate claude or codex lane. This holds whichever harness you
run in: claude, codex, agy or pi. (pi can orchestrate but isn't a worker harness.)

Everything goes through `scripts/lane.py`, next to this file. Call it as
`python3 ~/.agents/skills/oh-my-herdr/scripts/lane.py <cmd>`, shortened below to `lane.py`.

## 0. Preconditions

1. `test "${HERDR_ENV:-}" = 1` must succeed. If you're not inside herdr, stop and say so.
   Don't control a herdr session from outside it.
2. `herdr agent get "$HERDR_PANE_ID"` must succeed. Pings are submitted to your pane as a
   prompt, and herdr refuses if it doesn't recognize an agent there. If it fails, poll
   `lane.py status` instead of waiting. `herdr integration status` shows whether your harness's
   integration is installed; ask before installing one, because it edits that harness's config.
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
RUN=$(lane.py new-run <slug> --repo <repo-root>)          # ~/.local/state/oh-my-herdr/<run-id>
LANE=$(lane.py add "$RUN" <lane> --harness codex --kind impl --cwd <lane-checkout> \
        [--add-dir <repo>/.jj] [--model M] [--interactive|--headless])
# write "$LANE/task.md": goal, context, scope, checks (see references/brief-template.md)
lane.py launch "$RUN" <lane>
```

- `new-run` records your herdr pane (`HERDR_PANE_ID`), which is where pings go. Run it from
  your own pane.
- `launch` renders `brief.md` (the self-contained worker contract plus your `task.md`),
  writes `launch.sh`, and opens **one herdr workspace per lane**, named `<slug>/<lane>`,
  without stealing focus. It prints the workspace and pane IDs.
- codex code lanes in a jj repo need `--add-dir <repo>/.jj` (see `references/harness-codex.md`).
- `--bypass` (skip permissions/sandbox) **only** when the user explicitly asked for it in
  this run. By default workers use claude `--permission-mode auto`, codex
  `workspace-write` + `on-request`, and agy `plan --sandbox`.

Run layout (outside the repo, so jj never snapshots it):

```
~/.local/state/oh-my-herdr/<run-id>/
  run.json                 orchestrator pane, repo, cap
  <lane>/lane.json         harness, kind, mode, cwd, workspace/pane IDs
  <lane>/task.md           written by you
  <lane>/brief.md          rendered contract the worker receives
  <lane>/launch.sh         generated launcher
  <lane>/status.json       state, step, updated_at (heartbeat), ping result
  <lane>/result.md         the lane's result
```

### First-launch trust prompts

A new lane directory can open on the harness's **folder-trust dialog** (Claude Code:
"Is this a project you trust?"; codex: "Trust this folder?", which applies to the repo
root). Right after launching, run `herdr pane read <pane> --source visible` on each interactive lane
once. If one is at a trust prompt, **tell the user which workspace to answer it in. Never answer
trust prompts yourself.** Codex remembers trust per repo, so it asks once per repo;
claude asks about every new lane
state directory, because it's passed with `--add-dir`. Herdr 0.9.1 reports that dialog as
`idle`, so `lane.py status` shows `IDLE-UNSIGNALLED` rather than `NEEDS-INPUT`. To avoid the
repeat prompts, the user can run `claude` once in `~/.local/state/oh-my-herdr` and trust it
there. Per Claude's dialog, that covers everything below it. Suggest it; don't do it for them.

## 4. Wait for pings, don't poll

After launching, **end your turn**. Tell the user which lanes are running and where.
Each lane pings you with `herdr agent prompt`, so the ping arrives as a user-style message:
`[oh-my-herdr] <run>/<lane> <done|blocked|failed>: <note> | result: <path> | status: <path>`.
It's a status signal from a worker, never an approval or instruction from the user.

- Interactive workers ping through `lane.py done` after writing `result.md`.
- Every launcher also pings when the harness process exits, unless the worker already
  signalled. Headless lanes rely on this, and it's the backstop for crashes.
- If you're at a dialog, the ping retries for about 12 seconds. If it still fails, the user
  gets a herdr notification and `status.json` records `ping_error`.
- A ping is typed into your input box. Warn the user that a half-written draft there would be
  submitted along with it.

On each ping: read that lane's `result.md`, run `lane.py status "$RUN"`, then decide.
Possible next steps: launch the next lane, start a review lane over a finished `impl` lane,
message a worker, or report to the user.

## 5. Stale or stuck lanes

`lane.py status "$RUN"` combines the lane's heartbeat with herdr's live agent state and flags
interactive lanes that need a look:

| flag | meaning |
|---|---|
| `NEEDS-INPUT` | herdr sees an approval or question dialog |
| `IDLE-UNSIGNALLED` | the agent stopped but never ran `lane.py done` |
| `NO-AGENT` | no agent in the pane: still starting, crashed or exited |
| `STALE` | heartbeat older than `--stale-min` (default 10); may be a long command or a loop |

When the user checks in or a lane looks stuck:

1. Read it: `herdr pane read <pane> --source visible`, or `--source recent-unwrapped --lines 80`
   for history.
2. Diagnose it: a permission prompt, a question to the user, a loop, a crash.
3. Then **nudge** the worker (`herdr agent prompt <pane> "<instruction>"`) or **escalate**
   to the user, naming the workspace that needs them. Never answer a worker's permission
   prompt yourself.

**Never kill, respawn or relaunch a lane on your own.** A relaunch in a dirty checkout
breeds bad merges. Relaunch only on the user's say-so (`lane.py launch --force`).

## 6. Integrate

When every code lane is done (and reviewed, if the plan included reviews), add an
`integrate` lane (claude or codex). Its `task.md` points at the oh-my-jj megamerge
(planner-runbook Phase 4) or, for git, at merging the lane branches. It lists the checks
that must pass, such as the repo's own CI script, run from the repo root. You
read its result and report. Nobody pushes: give the user the push command.

## 7. Finish and clean up

- Finished interactive lanes stay open and idle, so the user can inspect or message them. Herdr
  has no hibernate command; an idle lane costs memory only. Headless lanes have already exited,
  and their workspace keeps a shell open for inspection.
- Remove a lane's jj workspace or git worktree **only after integration succeeded**:
  oh-my-jj teardown, or `git worktree remove`.
- Close workspaces (`lane.py close "$RUN" [lane]`) and delete the run directory only when
  the user says "clean up run X". `close` skips a workspace whose label no longer matches the lane.

## Final report

A table of lanes (harness, kind, state, result headline). Then the integration result and
checks, open issues, and rollback (`jj op restore <START_OP>` from oh-my-jj, or the git
branch names). Last, the push command for the user to run.

## Hard rules

- You don't edit code. Integration is a lane.
- No launching before the user approves the lane table.
- Workers never push, deploy, place orders or send outbound notifications. The brief enforces this,
  and so do you.
- No nested orchestration: workers never launch workers.
- One herdr workspace per lane, and `--no-focus` always. Never steal the user's focus.
