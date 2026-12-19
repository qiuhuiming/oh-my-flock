# codex lanes (OpenAI Codex CLI)

| Mode | Command (inside the lane's `launch.sh`) |
|---|---|
| interactive | `codex -s workspace-write -a on-request -c sandbox_workspace_write.network_access=true -C <cwd> --add-dir <LANE_DIR> [...] [-m M] "$PROMPT"` |
| headless | `codex exec -s workspace-write\|read-only -c sandbox_workspace_write.network_access=true -C <cwd> --add-dir <LANE_DIR> [...] [-m M] -o result.md "$PROMPT"` |
| `--bypass` | `--dangerously-bypass-approvals-and-sandbox` replaces `-s`/`-a`/`-c`. Only when the user explicitly asked |

- Review, consult and research lanes get `-s read-only`. Implementation, integration and
  test lanes get `-s workspace-write`, which can write only in `-C <cwd>` and the `--add-dir`
  paths.
- **jj workspaces:** a secondary jj workspace writes into the main repo's `.jj/` store. Pass
  `--add-dir <repo>/.jj` on `lane.py add` for codex code lanes in a jj repo, or the worker's
  `jj` commands fail with permission errors.
- `network_access=true` is set so the sandboxed worker can reach the herdr unix socket for
  `lane.py done` pings. If you remove it and pings break, the launcher's exit ping is
  still the backstop.
- **Receiving messages:** pings are typed into the orchestrator's pane, so a codex
  *orchestrator* needs no extra setup. `herdr integration install codex` improves herdr's state
  detection; it edits `~/.codex`, so ask the user first.
- `codex exec` exits with rc=1 ("Not inside a trusted directory") if the lane's cwd isn't in a
  git repo or a trusted directory. Use an interactive lane there, or ask the user to trust it.
- `codex exec -o result.md` writes the agent's final message to the result file. The pane
  shows progress while it runs.
- Lane workspaces under `<repo>/.worktrees/` inherit the repo's codex project trust.
- Reading a codex pane: `herdr pane read <pane> --source visible`. A full-screen TUI may leave
  scrollback empty, so the viewport is the reliable source.
