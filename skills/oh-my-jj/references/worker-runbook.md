# `jj-worker` Runbook — Lane Execution, Progression & Dynamic DAG Surgery

Use this runbook when assigned a lane (`[LANE-X]`) and dedicated workspace
(`<ws>`) inside a `jj` multi-agent DAG. All Iron Laws from
[SKILL.md](../SKILL.md) apply.

---

## 1. Worker Boundaries

1. **Stay in your workspace**: Only edit files inside your assigned `<ws>`
   directory, and prefix every `jj` call with `jj -R <ws>`.
2. **Stay in your lane**: Only `edit` Change IDs tagged with your assigned
   `[LANE-X]` (or commits you inserted inside your own lane). **Never** `edit`
   or `squash --into` a Change ID owned by another active worker.
3. **Never touch sibling workspaces or bookmarks**: Leave cross-lane merging,
   workspace teardown, and bookmark updates to `jj-planner`.

---

## 2. Node Startup Protocol (Readiness Gate + 3-Step Warmup)

Run this sequence **every time** you wake up or advance onto a new node, before
editing any files:

### Step 0 — Sync Stale State & Check Upstream Readiness
```bash
# 0a. Sync working copy if another lane rewrote an upstream ancestor.
#     Safe at node entry (clean disk). Mid-task with unsnapshotted edits,
#     run `jj -R <ws> --no-pager st` first (see recipes.md Playbook B).
jj -R <ws> workspace update-stale

# 0b. Dependency readiness gate: check if any parent is still an unfinished [TASK-...]
jj -R <ws> --no-pager log --no-graph \
  -r 'parents(@) & description(substring:"[TASK-")' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'

# 0c. Check for inherited conflicts from upstream rebases
jj -R <ws> --no-pager resolve --list
```

- **If Step 0b is non-empty**: An upstream cross-lane dependency is not finished
  yet. Stop and report **BLOCKED** (listing the blocking Change IDs) instead of
  coding against an empty skeleton.
- **If Step 0c is non-empty**: Resolve conflict markers in `<ws>`, then run
  `jj -R <ws> --no-pager st` to clear conflicts before starting task work.

### Step 1 — Assemble Three-Layer Context
```bash
# (a) Current node task specification
jj -R <ws> --no-pager log --no-graph -r @ -T 'description'

# (b) Remaining roadmap for THIS lane only (prevents over-engineering and avoids sibling lane bleed)
jj -R <ws> --no-pager log --no-graph \
  -r '@:: & description(substring:"[LANE-X]")' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'

# (c) Real code landed in direct parents (eliminates doc-vs-code drift)
jj -R <ws> --no-pager diff -r 'parents(@)'
```

*(Optional)* If you need a concise summary of already-completed ancestors in
your ancestry chain:
```bash
jj -R <ws> --no-pager log --no-graph -r 'trunk()..@-' \
  -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'
```

---

## 3. Implement, Snapshot, Verify & Clean Description

1. Edit files directly inside `<ws>` (no `git add`).
2. Flush the working copy snapshot into the shared `.jj/repo`:
   ```bash
   jj -R <ws> --no-pager st
   ```
3. Run the verification commands specified in the task description until all
   checks pass.
4. **Mark node `DONE`**: Replace the verbose `[LANE-X][TASK-...]` task spec
   with a clean Conventional Commit message:
   ```bash
   jj -R <ws> describe -m "feat(user): implement User model and CRUD repository"
   ```
   Removing the `[TASK-` prefix automatically unblocks any downstream cross-lane
   node waiting on this commit.

---

## 4. Advance Along the Lane (Reusing Build Cache)

- **Branch-safe default (recommended)** — Discover the next hop dynamically,
  strictly filtered to your lane tag so diamond merges never pull you into
  another worker's node:
  ```bash
  # Find the next unstarted node in this lane
  jj -R <ws> --no-pager log --no-graph \
    -r 'children(@) & description(substring:"[LANE-X]")' \
    -T 'change_id.short() ++ " | " ++ description.first_line() ++ "\n"'

  # Advance pointer (auto-snapshots @, auto-rebases descendants, reuses build cache)
  jj -R <ws> edit "<NEXT_CHANGE_ID>"
  ```
- **Linear-only shortcut** — Only when `@` has a single child that belongs to
  your lane (must pass `--edit` unless `ui.movement.edit = true`):
  ```bash
  jj -R <ws> next --edit
  ```
- **End of lane**: When `children(@) & description(substring:"[LANE-X]")`
  returns empty, run `jj -R <ws> --no-pager st`, verify zero conflicts in your
  ancestry (`jj -R <ws> --no-pager log --no-graph -r '(trunk()..@) & conflicts()'`),
  and hand off your final Change ID + verification results to the planner.

---

## 5. Back-Patching Same-Lane Ancestors (`squash --into`)

If working on a downstream node (`A3`) reveals a missing field or bug in an
earlier node of **your own lane** (`A1`), fix the file directly in `<ws>` and
fold just that file back into `A1`:

```bash
jj -R <ws> squash --into "<CHANGE_A1>" path/to/schema.rs
```

`jj` automatically rebases `A2`, `A3`, and any cross-lane dependents onto the
updated `A1` while keeping your build cache hot.

---

## 6. Dynamic DAG Surgery (Mid-Flight Adjustments)

When reality diverges from the initial skeleton plan, reshape the local DAG
non-interactively without losing history:

| Scenario | Non-Interactive Command & Behavior | Impact on Other Lanes |
|---|---|---|
| **Insert a lane-local prerequisite refactor** | `jj -R <ws> new -B @ -m "[LANE-X][REFACTOR] ..."`<br>Implement, verify, clean message, then `jj -R <ws> edit <ORIG_ID>` | **Zero** (inserted strictly before `@`) |
| **Insert a shared refactor needed by sibling lanes** | `jj -R <ws> new -A <SHARED_UPSTREAM_ID> -m "refactor: ..."`<br>(Coordinate with planner before modifying shared ancestry) | Sibling lanes auto-rebase and must run `workspace update-stale` |
| **Split an unstarted empty skeleton node** | `jj -R <ws> describe -m "[LANE-X][TASK-A2a] ..."`<br>`jj -R <ws> new --no-edit -A @ -m "[LANE-X][TASK-A2b] ..."` | **Zero** (downstream nodes shift cleanly) |
| **Split an already-coded node by file** | `jj -R <ws> split -m "feat: first part" path/to/file1` | `file1` stays in parent; remaining files move to new child commit |
| **Extract a prerequisite helper while coding** | `jj -R <ws> split -B @ -m "refactor: extract utility" path/to/utils` | **Zero** (extracted cleanly before `@`; remaining edits stay in `@`) |
