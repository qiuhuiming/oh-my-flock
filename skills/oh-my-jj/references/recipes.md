# oh-my-jj Recipes & Troubleshooting

Non-interactive command reference and single-agent playbooks for AI agents using
Jujutsu (`jj`). For multi-agent DAG orchestration, see
[planner-runbook.md](./planner-runbook.md) and
[worker-runbook.md](./worker-runbook.md).

---

## 1. Colocated Repo Setup & Recommended Config

Initialize `jj` inside an existing Git repo (zero disruption to Git/CI/teammates):
```bash
jj git init --colocate
```

Recommended personal `~/.config/jj/config.toml` additions for smooth human +
agent use (keep interactive editor intact for humans; inject
`EDITOR=true JJ_EDITOR=true` or `--config 'ui.editor="true"'` in agent commands):
```toml
[user]
name = "Your Name"
email = "you@example.com"

[ui]
default-command = "log"
paginate = "auto"
# editor = "true"  # optional: hard-seal editor in dedicated agent environments

[git]
auto-local-bookmark = false
```

---

## 2. Non-Interactive Command Cheat Sheet

Always include `--no-pager` on read/inspection commands, and run agent shells
with `EDITOR=true JJ_EDITOR=true` (or `--config 'ui.editor="true"'`). Prefix any
command with `-R <workspace_dir>` to target another workspace directly.

| Goal | Exact Non-Interactive Command |
|------|-------------------------------|
| Capture rollback op-id | `jj --no-pager op log -n 1 --no-graph -T 'id.short() ++ "\n"'` |
| Inspect repo graph | `jj --no-pager log -r 'trunk()..@ \| @ \| @-'` |
| Extract Change ID by tag | `jj --no-pager log --no-graph -r 'description(substring:"[TASK-A1]")' -T 'change_id.short()'` |
| Inspect status / diff | `jj --no-pager st` / `jj --no-pager diff --stat` |
| Diff two revisions | `jj --no-pager diff --from <A> --to <B>` |
| Start fresh revision | `jj new <parent_or_trunk> -m "wip: <summary>"` |
| Create skeleton without switching | `jj new --no-edit <parent> -m "<spec>"` |
| Insert commit before / after | `jj new -B <id> -m "<msg>"` / `jj new -A <id> -m "<msg>"` |
| Set/update message | `jj describe -r <id> -m "feat: <summary>"` |
| Finalize `@` & start next | `jj commit -m "feat: <summary>"` |
| Jump to edit change | `jj edit <change-id>` |
| Advance linearly to child | `jj next --edit` |
| Target another workspace | `jj -R <ws_dir> <subcommand>` |
| Sync stale workspace | `jj -R <ws_dir> workspace update-stale` |
| Fold `@` into parent | `jj squash` |
| Fold specific files into target | `jj squash --into <change-id> <path1> <path2>` |
| Auto-route fixes into stack | `jj absorb` |
| Split files into earlier commit | `jj split -r <id> -m "<first msg>" <path1> <path2>` |
| Extract files before `@` | `jj split -B @ -m "<msg>" <path1> <path2>` |
| Rebase branch onto trunk | `jj rebase -b <id> -d 'trunk()'` |
| Rebase single commit | `jj rebase -r <id> -d <dest>` |
| Reset `@` to parent (keep commit) | `jj restore --from @-` |
| Restore single file from parent | `jj restore --from @- <path>` |
| Drop unwanted commit | `jj abandon <change-id>` |
| Undo last jj operation | `jj undo` |
| Restore exact prior op | `jj op restore <op-id>` |

---

## 3. High-Value Revsets for Agents

| Revset | Meaning |
|--------|---------|
| `@` / `@-` / `@--` | Current working copy / parent / grandparent |
| `parents(@)` / `children(@)` | Direct parents / direct children of `@` |
| `heads(@::)` | Leaf descendants reachable from `@` |
| `trunk()` | Mainline branch (auto-detected `main`/`master`) |
| `trunk()..@` | All commits in the current stack above mainline |
| `mutable()` | All local commits safe to rewrite (not immutable trunk/tags) |
| `conflicts() & mutable()` | Mutable commits currently containing unresolved conflicts |
| `mine() & mutable()` | All of your local work-in-progress revisions |
| `description(substring:"[TASK-A1]")` | Commits whose description matches an exact tag |
| `<workspace>@` | Working-copy commit of another workspace (e.g., `worker-1@`) |

---

## 4. Playbooks

> **Multi-Agent Parallel / DAG Orchestration**: See
> [planner-runbook.md](./planner-runbook.md) (`jj-planner`) and
> [worker-runbook.md](./worker-runbook.md) (`jj-worker`).

### Playbook A: Non-Blocking Rebase & Conflict Resolution
```bash
# 1. Fetch & rebase stack onto latest trunk
jj git fetch
jj rebase -b @ -d 'trunk()'

# 2. Check which commits have conflicts (never stops mid-rebase!)
jj --no-pager log -r 'conflicts() & mutable()' --no-graph \
  -T 'change_id.short() ++ " " ++ description.first_line() ++ "\n"'

# 3. For each conflicted Change ID (oldest ancestor first):
jj edit <conflicted-id>
jj --no-pager resolve --list
# Read conflicted files, resolve <<<<<<< / %%%%%%% / +++++++ / >>>>>>> markers
# Verify conflict cleared & tests pass:
jj --no-pager st
# Descendants automatically rebase with the resolution!
```

### Playbook B: Handling `The working copy is stale` Safely
Occurs when another workspace rewrote an ancestor of this workspace's `@`.
1. At clean task entry (before editing files), running `workspace update-stale`
   directly is safe.
2. Mid-task, first check whether this directory has unsnapshotted edits you
   care about (inspect recent file mtimes or back up modified files if unsure).
3. Run:
   ```bash
   jj workspace update-stale
   ```
4. Verify state with `jj --no-pager st` and `jj --no-pager log -n 5`.
   If anything unexpected happened, recover via `jj undo` or `jj op log`.

### Playbook C: Non-Interactive Stack Splitting (`Draft -> Clean Stack`)
Suppose `@` has refactor + feature + test edits mixed across files:
```bash
# 1. Split pure refactor files into the first commit (parent)
jj split -m "refactor: extract shared parser" src/parser.py

# 2. Split core feature files into the second commit
jj split -m "feat: support streaming mode" src/stream.py src/api.py

# 3. Describe the remaining test files in the tip commit
jj describe -m "test: cover streaming edge cases"

# 4. Verify the whole stack
jj --no-pager log -r 'trunk()..@'
```

### Playbook D: Preparing for GitHub PR (User Executes Push)
Agent prepares bookmark locally (or suggests the exact push command):
```bash
# Option 1: Named branch (recommended for PRs)
jj bookmark set feat/my-change -r <tip-change-id>
# Hand to user:
# jj git push --bookmark feat/my-change --allow-new

# Option 2: Auto-named branch from Change ID
# Hand to user:
# jj git push -c <tip-change-id>
```
