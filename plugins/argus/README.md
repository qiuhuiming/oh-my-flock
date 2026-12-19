# Argus

In Greek myth, Argus was the herdsman with a hundred eyes, and some of them were always open.

This herdr plugin keeps an eye on your Claude Code and Codex background sessions. It shows them in the
bottom-left agent panel and lets you answer them without leaving the pane you're in.

    ▾ agent-dashboard  ✻1 ֎1
      ├ 1 ▲ Fix login flow
      │     ✻ claude agent-dashboard
      │     Should I merge both PRs?
      └ 2 ● Update docs
            ֎ codex agent-dashboard

▲ needs you · ✗ failed · ● working · ✓ finished, not seen yet · ○ idle

## Keys

`ctrl+b a` turns on the panel's keys, starting at the session that needs you most. The list stays in the
panel; a small bar shows the selected session's question and last message.

| Key | What it does |
|---|---|
| `↑` `↓`, `1`-`9` | move, jump |
| `enter` | open it, in its existing tab if it has one |
| `r` | reply without opening it |
| `e` | alias, kept only in herdr; empty goes back to the original name |
| `space` | hide it until something changes |
| `x`, `d` | archive, delete (Codex only); both wait for `y` |
| `n` then `1`-`4` | new Claude, Codex, Agy or Pi in a new tab, in the current folder |
| `t` | tree or flat; `ctrl+b A` does this from anywhere |
| `a` | all sessions, with hidden and older ones; `/` finds |
| `i` | logos or plain symbols |
| `?`, `esc` | help, leave |

`option+1` to `option+9` open a session directly, without the bar.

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
3. Press `i` while the panel's keys are on.

The font holds the Claude, Codex, Antigravity and Pi logos. They belong to their owners.

## Good to know

- Finished sessions stay for 24 hours. Closing a session's tab hides it, the same as `space`.
- Every background session has a tab. Until you go there it's a light placeholder (about 20 MB). Then it
  runs `claude attach` or `codex resume`. Leaving the session brings the placeholder back.
- To make the list taller, drag the line above "agents" up. If it still doesn't fit, it turns pages while
  the keys are on, and the bar says which session you're at.
- Reading a finished session's result in the bar counts as seen.
- Replies never go into a permission prompt or a menu. Open the session for those.
- A reply that can't be confirmed is kept, and `r` brings it back.
- A session open in several panes is listed once.

## Files

| File | Contents |
|---|---|
| `panel.py` | what the panel lists, duplicates, and the watcher that keeps it current |
| `card.py` | the key bar and the full list |
| `session.py` | a session's tab: placeholder, then the live client |
| `sources.py` | reading Claude and Codex sessions, replying, archiving, deleting |
| `herdr.py`, `store.py`, `text.py` | herdr's socket, saved state, fitting text |

Aliases, hidden sessions and unsent replies are in `~/.local/state/herdr/plugins/local.argus/`. If
the panel stops updating, look at `last-error.txt` there.

Tests, which touch no real session: `python3 -m unittest`
