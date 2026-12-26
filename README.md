# oh-my-flock

Skills, plugins and extensions for running a flock of coding agents: Claude Code, Codex, Antigravity (`agy`) and Pi.

| What | What it does |
|---|---|
| [`skills/oh-my-cmux`](skills/oh-my-cmux/SKILL.md) | Splits a task into lanes and runs each one as an agent in its own cmux workspace |
| [`skills/oh-my-herdr`](skills/oh-my-herdr/SKILL.md) | The same in herdr |
| [`skills/oh-my-jj`](skills/oh-my-jj/SKILL.md) | Jujutsu (jj) workflow for one agent or many: checkpoints, lanes, review fixups |
| [`skills/context-entropy-reduction`](skills/context-entropy-reduction/SKILL.md) | Prunes redundant or stale agent instructions while keeping explicit rules and context agents cannot infer |
| [`plugins/argus`](plugins/argus/README.md) | herdr plugin that shows Claude and Codex background sessions in the agent panel, with a list to answer, alias, archive and start them |
| [Athena](plugins/athena/README.md) | A read-only secretary and CLI for reviewing pending decisions across Herdr agents |
| [`extensions/blackwall`](extensions/blackwall/README.md) | Pi extension that makes an Orca bot a coordinator: no shell or code edits, Orca commands only, typed questions to its owner |

## Install the skills

From this folder:

```sh
for dir in ~/.agents/skills ~/.claude/skills ~/.codex/skills; do
  mkdir -p "$dir" && cp -R skills/oh-my-* skills/context-entropy-reduction "$dir/"
done
```

Run it again after a change. Links would save you that, but Antigravity ignores skill folders that are
links.

`oh-my-cmux` and `oh-my-herdr` run their script from `~/.agents/skills`, so that folder is always needed.
Both only start when you call them by name, for example `/oh-my-herdr <task>` in Claude Code.

## Install the herdr plugin

See [its README](plugins/argus/README.md#set-up).

## Install the Pi extension

See [its README](extensions/blackwall/README.md#set-up).

## License

[MIT](LICENSE). It doesn't cover the Claude, Codex, Antigravity and Pi logos in
`plugins/argus/AgentIcons.ttf`: they belong to their owners.
