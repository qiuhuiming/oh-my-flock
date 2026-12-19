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
- `network_access=true` is set so the sandboxed worker can reach the cmux unix socket for
  `lane.py done` pings. With it, the ping worked (smoke run 2026-11-22). It is **not yet verified**
  whether pings fail without it. If you remove it and pings break, the launcher's exit ping is
  still the backstop.
- Codex's TUI showed "2 warnings" (f2 to view) during the smoke run. They're unread and didn't
  affect the lane.
- **Receiving messages:** a codex *orchestrator* needs cmux hooks installed once:
  `cmux hooks codex install`. That needs user approval, because it edits `~/.codex`. Without
  hooks, poll `lane.py status <RUN_DIR>` instead of waiting for pings.
- `codex exec -o result.md` writes the agent's final message to the result file. The pane
  shows progress while it runs.
- Lane workspaces under `<repo>/.worktrees/` inherit the repo's codex project trust.
- Reading a codex pane: `cmux read-screen --workspace <ws> --surface <s>` with **no** `--lines` or
  `--scrollback`. The full-screen TUI leaves scrollback empty.
