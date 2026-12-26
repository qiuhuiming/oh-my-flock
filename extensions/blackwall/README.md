# Blackwall

A [Pi](https://www.npmjs.com/package/@earendil-works/pi-coding-agent) extension that turns an
[Orca](https://www.orca.so) bot into a coordinator that cannot do the work itself. The bot keeps
Orca's items, workers, mail and waits; it loses the shell and the ability to edit code.

| Rule | How it is held |
|---|---|
| No code work | `bash` is off. `write` and `edit` work only on `MEMORY.md` and `memory/<topic>.md` in the bot's home. Any other tool call is blocked. |
| Orca commands only | One `orca` tool takes a list of arguments and runs the CLI with no shell. It runs coordination commands only: `bot item`, `bot reply`, `bot work`, `bot memory forget`, `orchestration`, `automations`, and read-only listings. |
| Decisions are well formed | `ask_owner_decision` is the only way to set an item to Needs you: a one-line question under 140 characters, context, two to four options and a recommended one. |
| The bot knows its open work | Each run starts with a board: the bot's open items, their workers and unanswered questions, read from Orca. |

The rules live in [`policy.ts`](policy.ts), with tests. [`index.ts`](index.ts) wires them into Pi.

## Set up

The bot must run on Pi (`orca bot set --bot <name> --agent pi`).

1. Copy the extension into the bot's home, so it loads for that bot and no other Pi session:

   ```sh
   BOT_HOME=~/.orca/bots/blackwall
   mkdir -p "$BOT_HOME/.pi/extensions/blackwall"
   cp extensions/blackwall/index.ts extensions/blackwall/policy.ts "$BOT_HOME/.pi/extensions/blackwall/"
   ```

2. Trust that folder in Pi. Orca starts Pi without a terminal, and Pi then skips a folder's
   extensions unless a saved decision trusts it. Add the home to `~/.pi/agent/trust.json`:

   ```json
   { "/Users/you/.orca/bots/blackwall": true }
   ```

A chat picks the extension up when its Pi process next starts. Run the copy again after a change.

## Limits

- It does not stop the bot from handing a worker a harmful task. A worker has a shell. The harness
  keeps the coordinator out of the code; it is not a security boundary against text that tells the
  bot what to dispatch.
- Silence is still the model's choice: Orca drops a final message that is only `NO_REPLY`, and
  nothing here forces that.
- `read`, `grep`, `find` and `ls` are not limited to a folder.
- `gh` is gone with the shell, so GitHub work goes through workers.

## Test

```sh
node --test extensions/blackwall/policy.test.ts
```
