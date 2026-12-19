# gemini lanes (agy)

Gemini is **advisor-only**: kind must be `review`, `consult` or `research`. It is always
headless and never edits code. `lane.py add` enforces this.

Command, inside the lane's `launch.sh`:

```bash
agy --mode plan --sandbox --output-format text [--add-dir D ...] [--model M] -p="$PROMPT" | tee result.md
```

- `lane.py` appends the same footer `call-gemini` uses ("answer inline, don't write a plan
  file or ask for approval"). Without it, plan mode writes `implementation_plan.md` and asks
  for approval instead of answering.
- `-p=` with `=` is deliberate: briefs start with `#`, and some flag parsers treat a separate
  argument starting with `-` or `#` oddly.
- No model flag unless the user names one. `agy models` lists them; `call-gemini` uses
  `gemini-4-neon-high`.
- The worker can't run `lane.py` from plan mode. The launcher saves stdout to `result.md`
  and sends the ping when agy exits.
- Gemini can **orchestrate** (run `lane.py`, `herdr`, `jj workspace`) only from an agy session
  in `--mode auto`. As orchestrator it still edits no code: integration is a claude or codex lane.
- For a quick inline question without a herdr pane, use `call-gemini` instead.
