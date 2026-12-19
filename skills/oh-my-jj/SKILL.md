---
name: oh-my-jj
description: >-
  Agent-native Jujutsu (jj) version control workflow for single-agent and
  multi-agent development. Use whenever operating inside a Jujutsu repository
  (`.jj/` exists), when the user invokes `oh-my-jj`, `jj`, `jj-checkpoint`,
  `jj-spike`, `jj-planner`, `jj-worker`, `jj-absorb`, or `jj-polish`, or when
  orchestrating green checkpoints, speculative forking, DAG-based multi-agent
  lane ownership and megamerge QA, review fixups, stacked commits, or colocated
  Git-to-jj initialization.
---

# oh-my-jj — Agent-Native Jujutsu Workflow

Treat `jj` revisions as cheap, reversible savepoints and graph primitives—not
just final commits.

## 0. Activation & Role Routing

1. Check whether the workspace uses `jj`:
   ```bash
   jj --no-pager root 2>/dev/null
   ```
2. **Pure Git repos**: If no `.jj/` exists, stay in Git. Never run
   `jj git init --colocate` unless the user explicitly asks to initialize `jj`.
3. **Verify `jj` is installed**: If `jj` is missing, inform the user
   (`brew install jj jjui`) and stop `jj` operations.
4. **Route by trigger / role** (load only the runbook you need):

| Trigger | Scope | Where to go |
|---|---|---|
| `jj-checkpoint` | Feature / bugfix / TDD with green savepoints (default) | Pattern A below + [recipes.md](./references/recipes.md) |
| `jj-spike` | Speculative forking / Best-of-N experiments | Pattern B below + [recipes.md](./references/recipes.md) |
| `jj-planner` | DAG skeleton design, lane workspaces, dispatch (subagents / `cmux`), teardown | Pattern C below -> read [planner-runbook.md](./references/planner-runbook.md) |
| `jj-worker` | Lane execution, progression, DAG surgery, QA execution | Pattern C below -> read [worker-runbook.md](./references/worker-runbook.md) |
| `jj-absorb` | Route review comments / lint fixes back into a stack | Pattern D below + [recipes.md](./references/recipes.md) |
| `jj-polish` | Split draft changes into a clean, reviewable stack | Pattern E below + [recipes.md](./references/recipes.md) |

---

## 1. Iron Laws (Never Violate)

1. **Non-interactive only (hard-sealed)**: Never allow `jj` to open an editor,
   diff tool, or pager.
   - Seal off interactive editors once via `EDITOR=true JJ_EDITOR=true`,
     `jj --config 'ui.editor="true"'` (note TOML string quotes—bare `=true`
     fails parsing), or `ui.editor = "true"` in `~/.config/jj/config.toml`
     (for agent-only environments), keeping individual commands clean.
   - Always pass `--no-pager` on read commands (`log`, `diff`, `op log`, `st`,
     `resolve --list`).
   - Always pass `-m "..."` with `describe`, `commit`, `new`, and `split` (plus
     explicit filesets for `split`).
   - Never run bare `jj describe`, bare `jj split`, `jj squash -i`, interactive
     `jj resolve`, or `jjui`/`lazyjj`.
2. **Machine-readable output**: Never parse default ASCII tree graphs
   programmatically. Always use `--no-pager --no-graph -T '<template>'` when
   extracting Change IDs, descriptions, or operation IDs.
3. **Single-master in colocated repos**: When `.jj/` exists alongside `.git/`,
   **all write operations go through `jj`**. Never run `git commit`,
   `git checkout`, `git switch`, `git reset`, `git rebase`, `git stash`, or
   `git merge`.
4. **Workspace isolation & concurrency**:
   - Address secondary workspaces explicitly via `jj -R <workspace_dir> <cmd>`
     rather than repeated `cd`.
   - **Never let two workspaces `edit` the same Change ID concurrently**
     (causes divergent changes). Assign disjoint lane/node ownership.
   - In scripted orchestrators sharing one `.jj/repo`, serialize `jj` CLI
     mutations with a lightweight mutex to keep `op log` clean and linear.
5. **Escape hatch before editing**: At the start of any write task, capture the
   starting operation ID:
   ```bash
   jj --no-pager op log -n 1 --no-graph -T 'id.short() ++ "\n"'
   ```
   Include `jj op restore <START_OP>` in the final handoff so the user can
   instantly revert everything.
6. **Never push without authorization**: Never run `jj git push` unless the
   user explicitly authorizes pushing in this session. Prepare clean commits
   and provide the ready-to-run push command instead.
7. **Change IDs over Commit IDs**: Always refer to revisions by their stable
   **Change ID** (alphabetic, e.g., `kxyz...`), never by mutable Commit Hashes,
   when planning, coordinating agents, or reporting to the user.
8. **Zero conflicts & Conventional Commits on handoff**: Before finishing,
   verify `jj --no-pager log -r 'conflicts() & mutable()' --no-graph` is empty,
   and ensure all temporary/skeleton descriptions (`wip:`, `spike:`, `tmp:`,
   `[LANE-X][TASK-...]`) are cleaned to Conventional Commits (`feat:`, `fix:`,
   `refactor:`, `test:`, `docs:`, `chore:`, with optional scope).

---

## 2. Core Agent Workflows (Choose the Right Pattern)

### Pattern A: Green-Checkpoint Loop (`jj-checkpoint`)
Never edit on top of an unknown dirty `@` or keep patching a broken spiral.
1. Capture `START_OP`. If `@` already has unrelated user edits, leave them
   untouched and start on a fresh child (`jj new -m "wip: <task>"`), or confirm
   intent.
2. Work in small, logical phases (e.g., refactor -> implementation -> tests).
3. **Freeze every green state**: As soon as tests/checks pass for a phase,
   describe it cleanly (`jj describe -m "..."`) and immediately run `jj new` to
   lock `@-` as a verified green checkpoint.
4. **Fast rollback on dead ends**: If an edit breaks things or enters a loop,
   do not hand-undo broken code—run `jj restore --from @-` (reset `@` to last
   green checkpoint) or `jj undo`, then try a clean approach.

### Pattern B: Speculative Forking / Best-of-N (`jj-spike`)
When 2+ hypotheses exist, fork anonymously from a shared `BASE` Change ID:
1. `jj new <BASE> -m "spike: approach A"` -> implement & measure/test.
2. `jj new <BASE> -m "spike: approach B"` -> implement & measure/test.
3. Compare objectively: `jj --no-pager diff --from <A> --to <B>` + test output.
4. Keep the winner (`jj describe -r <winner> -m "..."`) and clean up losers
   (`jj abandon <loser>`). Abandoned spikes remain recoverable via `op log`.

### Pattern C: Multi-Agent DAG & Lane Ownership (`jj-planner` / `jj-worker`)
Use for **any** parallel or multi-agent work—from 2 independent parallel
streams (2 lanes x 1 node) up to complex multi-stage dependency DAGs:
- **DAG as state machine**: Empty commits with structured
  `[LANE-X][TASK-ID]` descriptions serve as task specs (`TODO`), eliminating
  external task databases; cleaning the description to a Conventional Commit
  marks a node `DONE`.
- **Lane ownership**: The planner builds a fine-grained DAG and assigns each
  contiguous lane of nodes to one long-lived isolated workspace, preserving
  atomic rollback while reusing build caches (`target/`, `node_modules`) and
  LLM context continuity.
- **First-class conflicts & auto-rebase**: Upstream edits automatically rebase
  downstream commits; conflicts are recorded safely in commits without blocking
  the CLI.
- **Worker dispatch gate**: After building the skeleton DAG, ask the user
  whether to run lanes via **built-in subagents** (current harness) or
  **external CLI workers in `cmux`** (run through the **oh-my-cmux** skill;
  the user picks the harness per lane), unless already specified.
- **Runbooks**:
  - Planning the DAG, provisioning workspaces, dispatching workers, running
    megamerge QA, or tearing down -> Read
    [planner-runbook.md](./references/planner-runbook.md).
  - Executing an assigned lane inside a worker workspace -> Read
    [worker-runbook.md](./references/worker-runbook.md).

### Pattern D: Review & Lint Fixups (`jj-absorb`)
When fixing review comments, type errors, or formatting across a multi-commit
stack:
1. Ensure you are on a clean tip commit (`jj new -m "tmp: review fixes"`).
2. Apply all fixes and verify tests pass.
3. Run `jj absorb` to automatically route each hunk back into the ancestor
   commit in the stack that last modified those lines.
4. Inspect remaining edits (`jj --no-pager st`); manually place any unabsorbed
   changes with `jj squash --into <change-id> <paths>`, then drop the empty
   tip (`jj abandon` if empty).

### Pattern E: Draft -> Clean Stack (`jj-polish`)
Before handing a large change to the user for review:
1. Keep commits atomic and reviewable (e.g., `refactor` -> `feat` -> `test`).
2. Split mixed changes non-interactively by path:
   ```bash
   jj split -r <id> -m "refactor: extract helper" path/to/helper.py
   ```
   (Remaining paths stay in the child commit; describe it cleanly.)
3. Re-verify tests/linters on the final stack tip and ensure no stray `wip:`
   or empty commits remain (unless leaving an empty `@` on top is desired).

---

## 3. Handoff Report Format

At the end of a `jj` task, present:
1. **Stack summary**: Output of
   `jj --no-pager log -r 'trunk()..@ | @' --no-graph` (or concise Change ID list
   with one-line descriptions).
2. **Verification**: Checks/tests executed and results; confirm zero conflicts.
3. **Escape hatch**: Exact rollback command `jj op restore <START_OP>`.
4. **Next step (if ready to push)**: Suggested bookmark + `jj git push` command
   for the user to run.

---

## 4. Reference Runbooks

- [planner-runbook.md](./references/planner-runbook.md): `jj-planner` playbook
  for DAG skeleton design, lane/workspace provisioning, worker dispatch
  contract (subagents & `cmux` CLI panes), megamerge QA, teardown, and
  repo-wide rollback.
- [worker-runbook.md](./references/worker-runbook.md): `jj-worker` playbook for
  dependency readiness gates, 3-step warmup, snapshotting & message cleanup,
  lane progression, upstream `squash --into`, and dynamic DAG surgery.
- [recipes.md](./references/recipes.md): Core CLI cheat sheet, revsets,
  conflict resolution, `stale working copy` recovery, stack splitting, and
  colocated Git setup.
