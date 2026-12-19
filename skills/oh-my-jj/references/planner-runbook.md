# `jj-planner` Runbook — Multi-Agent DAG Architecture, Integration & Teardown

Use this runbook when orchestrating parallel or multi-stage work across
multiple agents (from 2 independent parallel streams up to complex diamond
dependency graphs). All Iron Laws from [SKILL.md](../SKILL.md) apply.

---

## 1. DAG State Machine & Naming Convention

The `jj` commit graph itself is the task database—no external tracker required:

- **Lane + Task Tag**: Prefix every unstarted skeleton commit's first line with
  `[LANE-<X>][TASK-<ID>] <short summary>` (e.g. `[LANE-A][TASK-A1]`).
  - `[LANE-<X>]` scopes worker lookahead and prevents a worker from walking
    into another lane across diamond/cross-lane merges.
  - `[TASK-<ID>]` uniquely identifies the node for exact revset lookup (always
    include the closing `]` in queries so `[TASK-A1]` never matches
    `[TASK-A10]`).
- **Implicit Node States**:
  - `TODO`: Description contains `[TASK-`.
  - `BLOCKED`: `parents(@) & description(substring:"[TASK-")` is non-empty.
  - `CONFLICTED`: Node appears in `conflicts()`.
  - `DONE`: Worker verified acceptance criteria and rewrote description to a
    clean Conventional Commit (removing `[LANE-...][TASK-...]`).
- **Global Design Docs**: Store shared architecture docs outside the working
  tree (e.g., `../plan/DESIGN.md`, read-only to workers) so they never pollute
  commits or cause merge conflicts.

---

## 2. Phase 1 — Capture Escape Hatch & Build the Skeleton DAG

Always capture `START_OP` first so the entire multi-agent run can be rewound
atomically:

```bash
START_OP=$(jj --no-pager op log -n 1 --no-graph -T 'id.short()')
```

Build empty skeleton commits with `--no-edit` and `-m`.

> **Critical**: `jj` automatically abandons commits that are both empty *and*
> have an empty description when you move off them. Always pass `-m` with the
> structured task spec.

```bash
# 1. Create root nodes for parallel lanes off trunk() (or an explicit BASE Change ID)
jj new --no-edit 'trunk()' -m "$(cat <<'EOF'
[LANE-A][TASK-A1] Define core user schema

## Goal
Define the User schema and validation rules.

## Scope & Constraints
- Modify only `src/schema/`

## Verification
- `cargo test --lib schema`
EOF
)"

jj new --no-edit 'trunk()' -m "$(cat <<'EOF'
[LANE-B][TASK-B1] Scaffold API router and middleware

## Goal
...
## Scope & Constraints
- Modify only `src/api/`
## Verification
- `cargo test --lib api::router`
EOF
)"

# 2. Extract Change IDs programmatically (include closing `]` to avoid prefix collisions)
CHANGE_A1=$(jj --no-pager log --no-graph -r 'description(substring:"[TASK-A1]")' -T 'change_id.short()')
CHANGE_B1=$(jj --no-pager log --no-graph -r 'description(substring:"[TASK-B1]")' -T 'change_id.short()')

# 3. Create serial downstream and cross-lane merge dependencies
jj new --no-edit "$CHANGE_A1" -m "$(cat <<'EOF'
[LANE-A][TASK-A2] Implement User model and CRUD repository
...
EOF
)"

jj new --no-edit "$CHANGE_B1" "$CHANGE_A1" -m "$(cat <<'EOF'
[LANE-B][TASK-B2] Wire User API endpoints to schema
...
EOF
)"
```

For simple independent parallel streams (no multi-hop dependencies), simply
create one skeleton commit per lane off `trunk()` (or `BASE`).

Inspect the planned DAG before spawning workspaces:

```bash
jj --no-pager log -r 'trunk().. & mutable()'
```

### Mandatory Dispatch Gate (Ask User After Building the DAG)

Once the skeleton DAG is ready, present the lanes, Change IDs, disjoint file
scopes, and `START_OP` rollback command, and **ask the user how to launch lane
workers** (unless they already specified it up front):

1. **Choose worker dispatch mode**:
   - **Option A — Built-in Subagents (current harness)**: Uses this harness's
     native subagent runner (e.g., `invoke_subagent` / Agent tool). Best for
     hands-off execution with automatic completion callbacks and no extra
     terminal setup.
   - **Option B — External CLI Workers via `cmux`**: Visible, steerable
     claude / codex / gemini (agy) workers, one `cmux` workspace per lane, run
     through the **oh-my-cmux** skill (mixing harnesses across lanes is fine).
2. **If Option B (`cmux`) is chosen, the user picks the harness per lane**
   (model only if they name one). oh-my-cmux's lane-table approval covers this.

---

## 3. Phase 2 — Provision Isolated Lane Workspaces

Assign each contiguous lane of nodes to one long-lived workspace. This keeps
per-node rollback granularity while reusing build caches (`target/`,
`node_modules`, `.venv`) and LLM context across sequential tasks.

> **Critical**: `jj workspace add` creates a fresh empty working-copy commit.
> Passing `-r "$START_NODE"` aligns the initial checkout with the skeleton tree
> (minimizing disk IO), and immediately running `edit "$START_NODE"` switches
> onto the skeleton node and auto-abandons the temporary empty commit.

```bash
jj workspace add --name worker-1 -r "$CHANGE_A1" ../ws-worker-1
jj -R ../ws-worker-1 edit "$CHANGE_A1"

jj workspace add --name worker-2 -r "$CHANGE_B1" ../ws-worker-2
jj -R ../ws-worker-2 edit "$CHANGE_B1"
```

### Workspace & Concurrency Rules
- **Disjoint ownership**: Every Change ID in the DAG belongs to at most one
  lane/workspace. Never point two workspaces at the same Change ID.
- **Colocated repos**: `jj workspace add` creates a Git worktree by default in
  colocated repos (`--colocate`). Pass `--no-colocate` if worker tools do not
  need `.git/` inside the secondary workspace.
- **Agent runtime isolation**: When dispatching subagents (e.g.,
  `invoke_subagent`), keep the subagent workspace on `inherit` and pass the
  explicit `../ws-worker-N` directory in its prompt. Do **not** layer a second
  worktree/share mode on top of `jj workspace add`, or workers will stop
  sharing the same `.jj/repo` DAG.
- **Concurrency & Mutex**:
  - In **scripted orchestrators**, guard `jj` write commands with a lightweight
    mutex to keep `op log` linear.
  - In **autonomous subagents**, rely on disjoint lane ownership (prevents
    divergent changes) and `jj -R <ws> workspace update-stale` at task entry.

---

## 4. Phase 3 — Worker Dispatch (Built-in Subagents vs. `cmux` CLI Harnesses)

Both dispatch modes use the exact same bounded prompt contract:

```text
Role: jj-worker (read `oh-my-jj` SKILL.md and `references/worker-runbook.md` first).
- Workspace directory: /abs/path/to/ws-worker-1  (workspace name: worker-1)
- Assigned lane tag: [LANE-A]
- Starting Change ID: <CHANGE_A1>
- Shared design doc (read-only): /abs/path/to/plan/DESIGN.md (if any)

Instructions:
1. Edit files ONLY inside your assigned workspace directory and run all jj
   commands with `jj -R <ws> --config 'ui.editor="true"'`.
2. Follow the worker runbook for every node in `[LANE-A]` until no
   `children(@) & description(substring:"[LANE-A]")` remain.
3. If an upstream cross-lane dependency is still `[TASK-...]` (blocked), pause
   and report the blocking Change IDs instead of guessing.
4. On completion, flush with `jj -R <ws> --no-pager st` and return:
   - Final lane head Change ID
   - Verification commands run and results
   - Confirmation of zero unresolved conflicts
```

### Option A — Built-in Subagents (Current Harness)

Use when the user prefers the current harness's native subagent capability:

1. Invoke one subagent per lane (e.g., `invoke_subagent` with `Workspace: "inherit"`
   — **never** layer a second worktree/share mode on top of `jj workspace add`,
   or workers will detach from the shared `.jj/repo` DAG).
2. Pass the prompt contract above with the explicit absolute workspace path
   (`/abs/path/to/ws-worker-N`).
3. Wait reactively for subagent completion messages (no polling loop).
4. If a downstream lane pauses **BLOCKED** on a cross-lane dependency, wake that
   existing subagent via `send_message` once the upstream Change ID is marked
   `DONE` (do not launch a duplicate worker on the same lane).

### Option B — External CLI Workers via `cmux` (Cross-Harness)

All `cmux` mechanics live in the **oh-my-cmux** skill
(`~/.agents/skills/oh-my-cmux/SKILL.md`). Do not hand-roll launchers, splits or
`cmux paste` here. Division of labour:

| oh-my-jj (this runbook) | oh-my-cmux |
|---|---|
| Skeleton DAG, `[LANE-X][TASK-…]` nodes, `START_OP` | Lane table + user approval of harness per lane |
| `jj workspace add` per lane under `<repo>/.worktrees/` | One cmux workspace per lane, launcher, rendered brief |
| Completion = node descriptions cleaned of `[TASK-` | Completion ping (`cmux agent message`) + `result.md` |
| Phase 4 megamerge QA, Phase 5 teardown | Heartbeats, stale-lane diagnosis, hibernation |

1. Run `oh-my-cmux` with one `impl` lane per jj lane: `--cwd <ws-dir>`, and for
   codex lanes `--add-dir <repo>/.jj` (the sandbox must reach the shared store).
2. oh-my-cmux briefs are self-contained—workers do **not** read this skill. Put
   the jj-worker essentials into each lane's `task.md`: the bounded prompt
   contract above (workspace path, `[LANE-X]` tag, starting Change ID,
   `jj -R <ws> --config 'ui.editor="true"'`, `--no-pager`, `-m` on every
   describe/new, stop and report **blocked** on cross-lane gates, clean
   descriptions to Conventional Commits).
3. A lane is done only when **both** its ping arrived and its nodes no longer
   carry `[TASK-`:
   ```bash
   jj --no-pager log --no-graph -r '<BASE>.. & description(substring:"[LANE-A]") & description(substring:"[TASK-")' \
     -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'
   ```
4. To unblock a downstream lane once its upstream is `DONE`, message the live
   worker—never paste into its TUI:
   ```bash
   cmux agent message <surface> "Upstream <UPSTREAM_ID> is DONE. Run jj workspace update-stale and continue <NODE_ID>."
   ```
5. Megamerge (Phase 4) runs as an oh-my-cmux `integrate` lane (claude or codex),
   since the orchestrator never edits code. Teardown (Phase 5) of jj workspaces
   happens only after integration succeeded; closing cmux workspaces follows
   oh-my-cmux §7.

---

## 5. Phase 4 — Megamerge Integration QA

Before integration, confirm no unfinished `[TASK-` skeletons remain:

```bash
jj --no-pager log --no-graph -r 'trunk().. & description(substring:"[TASK-")' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'
```

Combine all lane heads into a temporary QA workspace without polluting any
lane's independent history:

```bash
jj workspace add --name qa-runner \
  -r "$HEAD_LANE_A" -r "$HEAD_LANE_B" \
  -m "tmp: megamerge integration QA" \
  ../ws-qa

# Check for cross-lane conflicts (empty output = clean merge; note `resolve --list`
# exits with code 2 when no conflicts exist, so use `log -r 'conflicts()'` inside `&&` chains)
jj -R ../ws-qa --no-pager log --no-graph -r 'conflicts() & mutable()' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'
```

- **Fresh build artifacts in QA**: Ensure integration/E2E tests execute against
  binaries built inside `../ws-qa` (not stale shared `/tmp/...` binaries left
  over from earlier branches).

- **If conflicts exist**: Resolve conflict markers inside `../ws-qa` (or assign
  a resolver agent exclusively to `../ws-qa`), then run
  `jj -R ../ws-qa --no-pager st` to record the resolution.
- **Run full integration test suite** inside `../ws-qa` (either directly as
  planner, or by dispatching a `jj-worker` to `../ws-qa` like any other lane
  workspace).
- **Surgical bug attribution**: If integration tests uncover a bug belonging to
  a specific commit, fix it in `../ws-qa` and fold the fix directly into the
  owning Change ID:
  ```bash
  jj -R ../ws-qa squash --into "$OWNER_CHANGE_ID" path/to/fixed_file
  ```
  (Alternatively edit in the owning lane workspace—`qa-runner` automatically
  rebases; run `jj -R ../ws-qa workspace update-stale` before re-testing.)

---

## 6. Phase 5 — Finalize History, Teardown & Atomic Rollback

### 1. Choose Final History Shape
- **Option A — Keep the integration merge commit**:
  Clean `qa-runner@`'s description (`jj -R ../ws-qa describe -m "feat: integrate ..."`)
  and use `qa-runner@`'s Change ID as `<FINAL_CHANGE_ID>`.
- **Option B — Linearize the stack (preferred for clean PR review)**:
  Rebase Lane B onto Lane A's head, verify tests, abandon the disposable QA
  merge commit, and use the linear tip as `<FINAL_CHANGE_ID>`:
  ```bash
  jj rebase -s "$ROOT_LANE_B" -d "$HEAD_LANE_A"
  jj abandon 'qa-runner@'
  ```

### 2. Verify Zero Conflicts
```bash
jj --no-pager log --no-graph -r 'conflicts() & mutable()' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'
```

### 3. Tear Down Workspaces & Advance Bookmark
Always `workspace forget` before or alongside removing directories:

```bash
jj workspace forget worker-1 worker-2 qa-runner
rm -rf ../ws-worker-1 ../ws-worker-2 ../ws-qa

# PR workflow (default):
jj bookmark set feat/<topic> -r "<FINAL_CHANGE_ID>"

# Or direct local mainline integration (only when intended):
# jj bookmark set main -r "<FINAL_CHANGE_ID>"
```

Never run `jj git push` unless the user explicitly authorizes pushing.

### 4. Repo-Wide Atomic Time-Travel Rollback
If a multi-agent run goes off the rails at any point, restore the entire DAG
(all commits, rebases, and bookmarks) in one command:

```bash
jj --no-pager op log -n 10
jj op restore "$START_OP"
```
