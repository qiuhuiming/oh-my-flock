# Lane brief template

`lane.py launch` renders `brief.md` from everything below the marker. It fills the
`{{...}}` fields and puts the orchestrator's `task.md` into `{{TASK}}`. Workers never
read the skill, so this brief is their entire contract. Keep it self-contained.

## What goes in `task.md`

The orchestrator writes it. The rest of the brief is boilerplate.

- **Goal:** one or two sentences on the outcome, not the method.
- **Context:** decisions already made, constraints, and the user's preferences that apply.
  Name file paths rather than pasting files.
- **Scope:** the files or directories this lane owns, and what it must not touch.
- **For jj code lanes,** paste the oh-my-jj worker essentials: workspace path, assigned
  Change ID(s) and `[LANE-X]` tag, `jj -R <ws> --config 'ui.editor="true"'`, `--no-pager`
  on reads, `-m` on every describe/commit/new, the rule against editing Change IDs it
  doesn't own, and "clean `[TASK-` descriptions to Conventional Commits when a node is
  done". Keep the `[LANE-X]` tag in any description you dictate, or state that dropping it
  is intended. Tell it to keep build artifacts out of the change (`PYTHONDONTWRITEBYTECODE=1`,
  or check they're gitignored), because jj snapshots everything. On a cross-lane dependency
  it must stop and report **blocked**, not wait in a loop.
- **Checks:** the exact commands that prove the lane is done, such as tests or lint.
- **Review/consult lanes:** what to judge, and what kind of answer you want
  (ranked findings, an alternative design, a yes/no with reasons).

<!-- BRIEF-START -->
# oh-my-herdr lane brief: {{RUN_ID}} / {{LANE}}

You are a worker agent in a multi-agent run coordinated by another agent (the
orchestrator) through herdr. This brief is your whole contract. Follow it exactly.

- Lane: `{{LANE}}` (kind: {{KIND}}, harness: {{HARNESS}}, mode: {{MODE}})
- Working directory: `{{CWD}}`
- Lane state directory: `{{LANE_DIR}}`

## Rules

- {{READ_ONLY}}
- Never push (`git push`, `jj git push`), deploy, place orders (paper included), send
  outbound notifications, or touch credentials or `.env` files. If the task seems to need
  one of these, stop and report **blocked**.
- Never open interactive editors, pagers or TUIs. Never launch other agents, and
  never run `herdr` yourself: `lane.py` does the signalling.
- Stay inside your scope. Ask (report **blocked**) rather than guess on decisions that
  belong to the user or the orchestrator.

## Reporting

{{REPORTING}}

### Result format

```markdown
# {{LANE}}: <done | blocked | failed>
## Summary
<3-6 lines: what you did or found>
## Changes
<files changed, or jj Change IDs with one-line descriptions; "none" for read-only lanes>
## Checks
<commands run and their results>
## Open issues
<anything the orchestrator must decide or verify; "none" if nothing>
```

## Task

{{TASK}}
