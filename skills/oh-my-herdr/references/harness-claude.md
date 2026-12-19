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
- A Claude orchestrator that ends its turn is woken by a lane's ping, which `lane.py` submits to
  its pane with `herdr agent prompt`.
- Interactive lanes keep running after `done`. You can type into them, or message them with
  `herdr agent prompt <pane> "..."`. An idle session takes it at once and a busy one queues it.
  Herdr refuses with `agent_blocked` if the session is at a dialog.
- Headless `-p` prints only the final answer, so the pane stays blank until the lane finishes.
  Check liveness with `herdr pane read <pane> --source recent-unwrapped --lines 20`.
- Permission stalls: under `auto`, a risky command may still raise a prompt. `lane.py status`
  then flags the lane `NEEDS-INPUT`. Read the screen and tell the user which pane needs them.
