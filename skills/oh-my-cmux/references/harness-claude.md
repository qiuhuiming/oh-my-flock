# claude lanes (Claude Code)

`lane.py` builds these commands. This file explains them so you can debug a lane or
hand-launch one.

| Mode | Command (inside the lane's `launch.sh`) |
|---|---|
| interactive | `claude --permission-mode auto --add-dir <LANE_DIR> [--add-dir ...] [--model M] -n <lane> "$PROMPT"` |
| headless | `claude --permission-mode auto --add-dir <LANE_DIR> [...] [--model M] -p "$PROMPT" \| tee result.md` |
| `--bypass` | `--dangerously-skip-permissions` replaces `--permission-mode auto`. Only when the user explicitly asked |

- `--add-dir <LANE_DIR>` lets the worker write `result.md` and `status.json` outside its cwd.
  Add the repo root with `lane.py add --add-dir` when a lane needs to read outside its workspace.
- cmux's `claude` wrapper injects its hooks automatically. A Claude orchestrator that ends its
  turn is woken by a lane's `cmux agent message` ping.
- Interactive lanes keep running after `done`. You can type into them, or message them with
  `cmux agent message <surface> "..."`. A message reaches an idle session at once and a busy
  one at its next step.
- Headless `-p` prints only the final answer, so the pane stays blank until the lane finishes.
  Check liveness with `cmux read-screen --workspace <ws> --surface <surface> --lines 20`.
- Permission stalls: under `auto`, a risky command may still raise a prompt. Lane state then
  looks "running" with a stale heartbeat. Read the screen and tell the user which pane needs them.
