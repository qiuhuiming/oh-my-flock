# Athena

A secretary for a single local Herdr server. Run it from the oh-my-flock checkout alongside Argus. Requires Python 3.9+ and either Codex or Claude Code. No separate model API or Argus installation is needed.

## Try it

From the repository root, put the command on your PATH and install the [skill](../../skills/athena/SKILL.md).

```sh
ln -s "$PWD/plugins/athena/athena.py" ~/.local/bin/athena
ln -s "$PWD/skills/athena" ~/.agents/skills/athena
ln -s "$PWD/skills/athena" ~/.claude/skills/athena
athena demo
```

In a fresh shell inside Herdr, run `athena start --wake` for Codex or `athena start claude --wake` for Claude Code. This pane becomes the secretary. Codex starts with a read-only sandbox and a session-only Athena MCP tool over stdio. This tool can review workers and dismiss Athena events. It has no stop, worker input or arbitrary command operation. Claude starts in plan mode. Without `--wake`, ask for updates manually. The first prompt reviews existing sessions. Exiting the secretary or running `athena stop` ends the watcher. Stop leaves the agent running.

To use an existing dedicated agent instead, invoke the athena skill and ask it to run `athena register`. Add `--wake` for automatic prompts when Herdr has a native session ID. Registration preserves the existing agent's permissions. If its shell has no Herdr environment, use `athena start` in a new Herdr shell or link the optional plugin with `herdr plugin link "$PWD/plugins/athena"` from the repo root and choose a registration action in the agent pane. Ask the registered agent to review its inbox.

**Clear the secretary's input before switching away.** Automatic review submits a fixed prompt to the idle, unfocused secretary. Herdr can submit an unfinished draft with it. Keep this pane dedicated. Source text is never inserted in the prompt. No worker receives input.

## CLI

Each command prints JSON. Add `--json` for compact output. The CLI talks to one per-user watcher, including from a Codex daemon without inherited Herdr variables.

| Command | Result |
|---|---|
| `athena status` | Secretary, wake mode, pending count and last delivery error |
| `athena list`, `athena get <pane-or-session>` | Live workers and source coverage |
| `athena read <id> --turns 2` | Last two user turns and assistant text. Defaults to five. Use `--all` for history or `--screen` for a visible dialog |
| `athena diff <id> --reader my-review` | Advances this reader's cursor. First call returns available history. Screens return the current snapshot when changed |
| `athena search "keyword"` | Up to 50 matching snippets from current workers |
| `athena inbox`, `athena ack 1 2` | Review and dismiss individual event IDs. A newer event replaces the old one |

## Prototype limits

The watcher polls once per second. Blocked states, settled turns and 30-minute runs generate review candidates. Regular events wait five seconds and wake-ups are spaced at least 15 seconds apart. The watcher waits for the initial inbox check and pauses further prompts until the previous wake has led to an inbox read. A read updates the notification watermark and leaves events pending until acknowledged or superseded. Only the secretary decides which items warrant a user decision. Brief state changes between polls can be missed. A timed-out submission stays in the inbox for manual review.

Only recognized agents on this server are included, with one entry per known native session. Codex and Claude Code use local JSONL when a native ID or Argus placeholder maps to a unique log. Ambiguous or missing references fall back to visible text. Logs are best effort and can omit history. No matching by cwd or title. Dialogs and terminal output may contain sensitive material. Use on trusted sessions only. Text the secretary reads is sent to its configured model.

The queue and cursors live in memory. Closing a worker removes its events. Restarting rebuilds the inbox. The private socket and lock live in `~/.local/state/herdr/plugins/local.athena/`. Other local processes running as your user can access this socket. No transcript archive is created.

Offline tests from this folder use `python3 -m unittest`.
