# Argus

In Greek myth, Argus was the herdsman with a hundred eyes, and some of them were always open.

This herdr plugin keeps an eye on your Claude Code and Codex background sessions. It shows them in the
bottom-left agent panel and lets you answer them without leaving the pane you're in.

    ▾ agent-dashboard  ✻ 1  ֎ 1
      ├ 1 ▲ ✻ ⭐ Fix login flow
      │     Should I merge both PRs?
      └ 2 ● ֎ Update docs
            1h24m ↑ 58.5M ↓ 758.7k

▲ needs you · ✗ failed · ● working · ✓ finished, not seen yet · ◉ idle · ○ inactive

Idle sessions stay bright until the last turn has ended and more than eight hours have passed
without activity. If Argus can't confirm when the turn ended, it keeps the session bright.
The dim circle only changes the appearance of a session. It stays in the same place in the list.

While a Claude or Codex session works, the line below it says how long it has been at the current turn,
and the tokens the whole session has used: ↑ in, with what came from the cache, and ↓ out. Subagents
aren't counted.

## The list

`ctrl+a` opens it: a tree of your sessions by project, over the main area, starting at the one that needs
you most. Below the tree are the selected session's time and tokens, its folder with the git branch,
changes and worktree, its question and its last message. Select a project to see its folder.

It shows the active ones: all but the idle, plus the one you're in. `a` shows every session, with idle,
hidden and older ones.

| Key | What it does |
|---|---|
| `↑` `↓`, `1`-`9` | move, jump to that number in the panel |
| `←` `→` | fold, unfold a project; it stays that way |
| `enter` | open it, in its existing tab if it has one |
| `a` | active or all |
| `r` | reply without opening it |
| `p` | pin or unpin the selected session ⭐ |
| `e` | rename, kept only in herdr; empty goes back to the original name |
| `space` | hide it until something changes |
| `x`, `d` | archive, delete (Codex only); both wait for `y`, then close its panes too |
| `m` | menu with the above |
| `n` then `1`-`4` | new Claude, Codex, Agy or Pi in a new tab, in the current folder |
| `/` | search |
| `t` | tree or flat; `ctrl+b A` does this from anywhere |
| `i` | logos or plain symbols |
| `?`, `esc` or `ctrl+a` | help, close |

Search matches the folder path, original title, alias and agent name across all sessions. It ignores case.
Use spaces to combine terms, like `app login`. Press `enter` to keep the filter or `esc` to clear it
while typing. Press `/` again to edit the current filter.

With the mouse: click selects a session or folds a project, double-click opens, right-click has the menu,
and the wheel scrolls. herdr doesn't let plugins add a menu to the panel itself, so right-click works in
the list only.

`option+1` to `option+9` open a session directly, without the list.

Pinning adds ⭐ next to the session name in the panel, list and single-pane tabs named by Argus.
It stays until you press `p` again. It leaves the status, order and visibility alone.

## Set up

Needs herdr 0.9 or later, Python 3, and Claude Code or Codex.

1. Link it, from this folder: `herdr plugin link "$PWD"`
2. Add [`config.example.toml`](config.example.toml) to `~/.config/herdr/config.toml`, then run
   `herdr server reload-config`.
3. Switch to another herdr workspace once, or restart herdr. That starts the plugin.

`option+1` to `option+9` need `macos-option-as-alt` in the config of Ghostty or cmux.

For the agents' logos instead of ✻ ֎ Λ π:

1. Copy `AgentIcons.ttf` to `~/Library/Fonts`.
2. Add `font-codepoint-map = U+E4C0-U+E4C3=Agent Icons` to `~/.config/ghostty/config` and reload it.
3. Press `i` in the list.

The font holds the Claude, Codex, Antigravity and Pi logos. They belong to their owners.

## Good to know

- Finished sessions stay for 24 hours. Closing the last Herdr pane or tab for a Codex thread keeps
  it out of the panel even if its status changes. The conversation stays in Codex. To bring it back,
  press `ctrl+a`, then `a`, select the session and press `enter`, or resume it in a Herdr terminal.
  Use `space` to hide a session only until its next update. Closing an entire multi-tab workspace
  still lets Argus move its background sessions elsewhere.
- Every background session has a tab. Until you go there it's a light placeholder (about 20 MB). Then it
  runs `claude attach` or `codex resume`. Leaving the session brings the placeholder back.
- Single-pane agent tabs show the same icon as the panel, followed by the session name or alias.
  Press `i` in the list to switch both between logos and plain symbols. While the name loads, the tab
  shows the icon and agent name. The icon goes away when you return to the shell.
  Argus treats a label equal to the tab's position in its workspace as the default, even if you typed
  that number yourself. Other custom labels and tabs with multiple panes stay as you left them.
- To make the panel taller, drag the line above "agents" up.
- Reading a finished session's result in the list counts as seen.
- Archiving and deleting also stop a session that's still working, and close every pane that shows it.
  Other panes in the same tab stay. Agy, Pi and Claude in a plain terminal have nothing to archive, so
  there `x` only closes the pane.
- If Claude refuses to archive a session, for example because its worktree has unsaved work, nothing is
  closed and you see why.
- A session that's open in a terminal outside herdr can't be closed from here.
- `ctrl+a` no longer reaches the shell or the agents, where it goes to the start of the line. If you miss
  that, use another `key` in the config, such as `prefix+a`.
- Replies never go into a permission prompt or a menu. Open the session for those.
- A reply that can't be confirmed is kept, and `r` brings it back.
- A session open in several panes is listed once.

## Show TUI agents in Herdr App

The optional [Argus mod](app/main.js) mirrors the TUI panel on the same Mac. Keep the TUI
server and Argus running. Click a row to open the original terminal in an interactive app
tab. Click again to focus that tab. Input goes to the original program. If you see an Argus
placeholder card, press Enter there to open it. The mod never sends Enter for you.
Press Ctrl+B then Q to detach. Closing the app tab also leaves the original TUI process running.

With the default plugin state directory, run these from the Argus folder for a first install:

```sh
mkdir -m 700 ~/.local/state/herdr/plugins/local.argus/app
mkdir ~/.config/herdr-app/mods/argus
cp app/main.js app/mod.json ~/.config/herdr-app/mods/argus/
herdr-app check ~/.config/herdr-app/mods/argus
```

Open **Argus · TUI** from the app's command palette. For a permanent sidebar, duplicate
the main layout and add a block with `"content": {"mod":"argus"}` under `sidebar-lists`.
For multiple servers, select one by adding `"props":{"server":"<suffix>"}` inside
`content`, using the suffix of `app/panel-<suffix>.json`. Without a selection the mod
expects exactly one file. Switch back to the original layout to hide the sidebar copy.

The watcher publishes visible titles, project names, tools, status, terminal IDs, the TUI
socket path and question or failure previews in that private directory. Only a click starts
`~/.local/bin/herdr terminal attach` through the local app core, with no forced takeover.
The watcher writes on changes and every poll. The mod checks
once a second and marks data stale after 15 seconds. Click the count to hide idle sessions.
Hover a title for details. Click a blocked agent to see the prompt in its terminal.
The last snapshot remains on disk. Move the state directory's `app` subfolder aside to
stop publishing.

## Session matching

Argus uses the agent kind and the conversation ID together. It keeps a binding across a missing
hook report while the same client process owns the terminal. Without a reliable ID it uses a
unique title in the same folder.

- Claude Code can switch conversations inside `claude agents` without a new hook. A unique
  title in the picker identifies the selected conversation.
- Codex uses the thread ID. Before the first message, a new CLI session appears only in its
  original pane. Forks stay separate, child threads and side chats get no extra tabs,
  and a question keeps its alert on the original row.
- Pi reports a session file or an ID. Argus reads the ID from the file header when available.
  Pi stays in its own terminal.

## Files

| File | Contents |
|---|---|
| `panel.py` | what the panel lists, duplicates, closing panes, and the watcher that keeps it current |
| `card.py` | the list that `ctrl+a` opens |
| `session.py` | a session's tab: placeholder, then the live client |
| `sources.py` | matching panes to sessions for each agent, listing background sessions, replying, archiving, deleting |
| `usage.py`, `repo.py` | time and tokens from the sessions' logs, and what git says about a folder |
| `herdr.py`, `store.py`, `text.py` | herdr's socket, saved state, fitting text |

Aliases, pins, hidden sessions and unsent replies are in `~/.local/state/herdr/plugins/local.argus/`. If
the panel stops updating, look at `last-error.txt` there.

Tests, which touch no real session: `python3 -m unittest`
