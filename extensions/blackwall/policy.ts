// Pure rules of the Blackwall coordinator harness. No Pi or Orca imports, so they can be tested alone.
import * as path from "node:path";

/** The only tools the coordinator may call. Everything else is blocked in `tool_call`. */
export const ACTIVE_TOOLS = ["read", "grep", "find", "ls", "write", "edit", "orca", "ask_owner_decision"];

export type Verdict<T = {}> = ({ ok: true } & T) | { ok: false; reason: string };

// ---------------------------------------------------------------------------------------------
// orca commands
// ---------------------------------------------------------------------------------------------

/**
 * Orca commands the coordinator may run, with the most positional arguments each one takes
 * (from Orca's own command specs). A command that is not listed is refused, so a new Orca
 * command is closed until it is added here.
 */
const ORCA_COMMANDS: Record<string, number> = {
  // Items: the owner's view of the work.
  "bot item add": 0,
  "bot item set": 1,
  "bot item comment": 1,
  "bot item done": 1,
  "bot item cancel": 1,
  "bot item link": 20,
  "bot item reassign": 1,
  "bot item list": 0,
  "bot item show": 1,
  // The bot's own state and replies.
  "bot reply": 0,
  "bot list": 0,
  "bot chats": 0,
  "bot asks": 0,
  "bot work list": 0,
  "bot work forget": 0,
  "bot memory forget": 0,
  "bot connectors": 0,
  "bot tools": 0,
  // Workers and mail.
  "orchestration send": 0,
  "orchestration reply": 0,
  "orchestration ask": 0,
  "orchestration check": 0,
  "orchestration inbox": 0,
  "orchestration task-create": 0,
  "orchestration task-list": 0,
  "orchestration task-update": 0,
  "orchestration dispatch": 0,
  "orchestration dispatch-show": 0,
  "orchestration request-show": 0,
  "orchestration brief": 0,
  "orchestration worker-start": 0,
  "orchestration worker-show": 0,
  "orchestration worker-read": 0,
  "orchestration worker-stop": 0,
  "orchestration worker-abandon": 0,
  "orchestration worker-release": 0,
  "orchestration worker-keep-open": 0,
  "orchestration worker-list": 0,
  "orchestration gate-create": 0,
  "orchestration gate-resolve": 0,
  "orchestration gate-list": 0,
  "orchestration run-create": 0,
  "orchestration run-use": 0,
  "orchestration run-current": 0,
  "orchestration run-list": 0,
  "orchestration run-show": 0,
  // Waits and reminders.
  "automations list": 0,
  "automations show": 1,
  "automations create": 0,
  "automations watch-pr": 1,
  "automations edit": 1,
  "automations trigger-options": 0,
  "automations remove": 1,
  "automations run": 1,
  "automations cancel-run": 1,
  "automations runs": 0,
  // Read-only views.
  status: 0,
  "repo list": 0,
  "repo show": 0,
  "worktree ps": 0,
  "worktree list": 0,
  "reference list": 0,
  "reference find": 1,
  "agent installed": 0,
  "agent models": 0,
  "agent list": 0,
  "agent show": 1,
  "agent read": 1,
  "skills list": 0,
  "skills get": 1,
};

const LONGEST_COMMAND = Math.max(...Object.keys(ORCA_COMMANDS).map((key) => key.split(" ").length));

/** Flags no command may carry: they point the CLI at an Orca server the owner did not choose. */
const DENIED_FLAGS = new Set(["pairing-code"]);

/** `bot item set` flags that ask the owner something. Those go through ask_owner_decision. */
const ASK_FLAGS = new Set(["ask", "option", "recommended", "multi"]);

export type OrcaCall = { command: string; argv: string[] };

/**
 * Check one orca call and return the exact argv to run.
 *
 * Orca's parser counts every token that is not a flag or a flag's value as part of the command,
 * wherever it stands (`bot tools --json add` runs `bot tools add`). So the argv is put in one
 * fixed shape first: command words and positional arguments, then flags, each value joined to
 * its flag as `--flag=value`. In that shape the leading words are the whole command.
 */
export function checkOrcaArgs(args: unknown): Verdict<OrcaCall> {
  if (!Array.isArray(args) || args.length === 0 || args.some((arg) => typeof arg !== "string")) {
    return { ok: false, reason: 'Pass args as a list of strings, for example ["bot", "item", "list"].' };
  }
  const tokens = args as string[];
  if (tokens[0].startsWith("-")) {
    return { ok: false, reason: "Start args with the command words, then its flags." };
  }

  const words: string[] = [];
  let index = 0;
  while (index < tokens.length && !tokens[index].startsWith("--")) {
    words.push(tokens[index]);
    index += 1;
  }

  const flags: string[] = [];
  const flagNames: Array<[string, string | true]> = [];
  while (index < tokens.length) {
    const token = tokens[index];
    if (!token.startsWith("--")) {
      return {
        ok: false,
        reason: `"${clip(token, 40)}" stands after a flag that already has its value. Put positional arguments before the flags.`,
      };
    }
    const body = token.slice(2);
    const equals = body.indexOf("=");
    if (equals !== -1) {
      flags.push(token);
      flagNames.push([body.slice(0, equals), body.slice(equals + 1)]);
      index += 1;
      continue;
    }
    const next = tokens[index + 1];
    if (next !== undefined && !next.startsWith("--")) {
      flags.push(`${token}=${next}`);
      flagNames.push([body, next]);
      index += 2;
      continue;
    }
    flags.push(token);
    flagNames.push([body, true]);
    index += 1;
  }

  let command: string | undefined;
  let commandLength = 0;
  for (let length = Math.min(words.length, LONGEST_COMMAND); length > 0; length -= 1) {
    const candidate = words.slice(0, length).join(" ");
    if (Object.hasOwn(ORCA_COMMANDS, candidate)) {
      command = candidate;
      commandLength = length;
      break;
    }
  }
  if (!command) {
    return {
      ok: false,
      reason:
        `orca ${clip(words.slice(0, LONGEST_COMMAND).join(" "), 60)} is not a coordination command. ` +
        "You can run: bot item, bot reply, bot work, bot memory forget, orchestration, automations, " +
        "and read-only listings (status, repo list, worktree ps, agent list|show|read, skills get). " +
        "Hand anything else to a worker with orchestration worker-start.",
    };
  }

  const positionals = words.length - commandLength;
  if (positionals > ORCA_COMMANDS[command]) {
    return {
      ok: false,
      reason: `orca ${command} takes at most ${ORCA_COMMANDS[command]} positional argument(s); "${clip(words[commandLength + ORCA_COMMANDS[command]], 40)}" is one too many.`,
    };
  }

  for (const [name, value] of flagNames) {
    if (DENIED_FLAGS.has(name)) {
      return { ok: false, reason: `--${name} is not available to you.` };
    }
    if (command === "bot item set") {
      const asksOwner =
        ASK_FLAGS.has(name) || (name === "status" && typeof value === "string" && isNeedsYou(value));
      if (asksOwner) {
        return {
          ok: false,
          reason: "To ask your owner for a decision, call ask_owner_decision. It sets the item to Needs you with the question.",
        };
      }
    }
  }

  return { ok: true, command, argv: [...words, ...flags] };
}

function isNeedsYou(status: string): boolean {
  return status.toLowerCase().replace(/[^a-z]/g, "") === "needsyou";
}

// ---------------------------------------------------------------------------------------------
// owner decisions
// ---------------------------------------------------------------------------------------------

export type OwnerAsk = {
  item: number;
  question: string;
  context: string;
  options: Array<{ label: string; detail?: string }>;
  recommended: number;
  expected_version?: number;
};

export const ASK_LIMITS = { question: 140, context: 700, contextLines: 8, label: 60, detail: 120 };

/** What is wrong with an ask, in words the model can act on. Empty when it is fine. */
export function askProblems(ask: OwnerAsk): string[] {
  const problems: string[] = [];
  const question = ask.question.trim();
  if (/[\r\n]/.test(question)) problems.push("question must be one line.");
  if (question.length >= ASK_LIMITS.question) problems.push(`question must be under ${ASK_LIMITS.question} characters; move the background to context.`);
  if (!question.endsWith("?")) problems.push("question must end with a question mark.");

  const context = ask.context.trim();
  if (!context) problems.push("context must say what your owner needs to know to decide.");
  if (context.length > ASK_LIMITS.context) problems.push(`context must be at most ${ASK_LIMITS.context} characters; link a report for more.`);
  if (context.split(/\r?\n/).length > ASK_LIMITS.contextLines) problems.push(`context must be at most ${ASK_LIMITS.contextLines} lines.`);

  if (ask.options.length < 2 || ask.options.length > 4) problems.push("give two to four options.");
  ask.options.forEach((option, index) => {
    const label = option.label.trim();
    const detail = option.detail?.trim() ?? "";
    const where = `option ${index + 1}`;
    if (!label) problems.push(`${where} needs a label.`);
    if (label.length > ASK_LIMITS.label) problems.push(`${where}: label must be at most ${ASK_LIMITS.label} characters.`);
    if (detail.length > ASK_LIMITS.detail) problems.push(`${where}: detail must be at most ${ASK_LIMITS.detail} characters.`);
    // Orca splits an option at its first bar into label and detail.
    if (/[|\r\n]/.test(label) || /[\r\n]/.test(detail)) problems.push(`${where}: no line breaks, and no "|" in the label.`);
  });
  const labels = ask.options.map((option) => option.label.trim().toLowerCase());
  if (new Set(labels).size !== labels.length) problems.push("options must differ.");

  if (!Number.isInteger(ask.recommended) || ask.recommended < 1 || ask.recommended > ask.options.length) {
    problems.push(`recommended must be the number of one option, 1 to ${ask.options.length}.`);
  }
  return problems;
}

/** The orca argv that puts one question on an item and sets it to Needs you. */
export function askArgv(ask: OwnerAsk): string[] {
  return [
    "bot",
    "item",
    "set",
    String(ask.item),
    "--status=needs-you",
    `--comment=${ask.context.trim()}`,
    `--ask=${ask.question.trim()}`,
    ...ask.options.map((option) => {
      const detail = option.detail?.trim();
      return `--option=${detail ? `${option.label.trim()} | ${detail}` : option.label.trim()}`;
    }),
    `--recommended=${ask.recommended}`,
    ...(ask.expected_version === undefined ? [] : [`--expected-version=${ask.expected_version}`]),
    "--json",
  ];
}

// ---------------------------------------------------------------------------------------------
// memory files
// ---------------------------------------------------------------------------------------------

const MEMORY_FILE = /^(?:MEMORY\.md|memory\/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*\/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.md)$/;

/**
 * Whether write/edit may touch this path: only MEMORY.md and Markdown notes under memory/ in the
 * bot's home. Works on the text of the path; the caller still has to rule out symbolic links.
 */
export function checkMemoryPath(rawPath: unknown, home: string): Verdict<{ relative: string }> {
  const refusal = {
    ok: false as const,
    reason: "You can write only MEMORY.md and memory/<topic>.md in your home. Code and other files are a worker's job.",
  };
  if (typeof rawPath !== "string" || !rawPath) return refusal;
  // Pi's file tools drop one leading "@", so the check has to read the path the same way.
  const given = rawPath.startsWith("@") ? rawPath.slice(1) : rawPath;
  if (given.includes("\\") || given.includes("\0") || given.startsWith("~")) return refusal;

  let relative = given;
  if (path.isAbsolute(given)) {
    const prefix = home.endsWith(path.sep) ? home : home + path.sep;
    if (!given.startsWith(prefix)) return refusal;
    relative = given.slice(prefix.length);
  } else if (given.startsWith("./")) {
    relative = given.slice(2);
  }
  if (relative.split("/").some((part) => part === "" || part === "." || part === "..")) return refusal;
  if (!MEMORY_FILE.test(relative)) return refusal;
  return { ok: true, relative };
}

// ---------------------------------------------------------------------------------------------
// the board
// ---------------------------------------------------------------------------------------------

const STATUS_WORDS: Record<string, string> = {
  planned: "Planned",
  in_progress: "In progress",
  waiting: "Waiting",
  needs_you: "Needs owner",
  done: "Done",
  canceled: "Canceled",
};

/** The open items and their workers as a few lines of text, from `orca bot item list --json`. */
export function formatBoard(items: unknown): string {
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) return "Board: you have no open items.";
  const lines = [`Board: ${list.length} open item(s), read from Orca as this run started. Read an item again before you act on a detail.`];
  for (const raw of list.slice(0, 30)) {
    const item = (raw ?? {}) as Record<string, any>;
    const status = STATUS_WORDS[item.status] ?? String(item.status ?? "?");
    lines.push(`#${item.number} [${status}] ${clip(item.title, 100)} (version ${item.version})`);
    if (item.doneMeans) lines.push(`  done means: ${clip(item.doneMeans, 160)}`);
    const question = questionText(item.question);
    if (question) lines.push(`  asked owner, no answer yet: ${clip(question, 200)}`);
    if (item.wait) lines.push(`  waits on: ${clip(typeof item.wait === "string" ? item.wait : (item.wait.note ?? JSON.stringify(item.wait)), 160)}`);
    for (const link of Array.isArray(item.links) ? item.links.slice(0, 8) : []) {
      if (link?.kind === "dispatch") {
        const id = link.latest ?? link.ref;
        const pr = link.pr ? ` · PR ${typeof link.pr === "string" ? link.pr : (link.pr.url ?? link.pr.number ?? "")}` : "";
        lines.push(`  worker dispatch:${id} · ${link.agent ?? "?"} · ${link.state ?? "?"} · ${clip(link.title, 80)}${pr}`);
      } else if (link?.kind) {
        lines.push(`  ${link.kind}: ${clip(link.title ?? link.ref, 100)}`);
      }
    }
  }
  if (list.length > 30) lines.push(`…and ${list.length - 30} more; list them with orca bot item list.`);
  return lines.join("\n");
}

function questionText(question: unknown): string {
  if (!question) return "";
  if (typeof question === "string") return question;
  const record = question as Record<string, any>;
  const asks = record.asks ?? record.questions;
  if (Array.isArray(asks)) return asks.map((ask) => ask?.prompt ?? ask?.question ?? "").filter(Boolean).join(" / ");
  return record.prompt ?? record.question ?? JSON.stringify(question);
}

export function clip(value: unknown, max: number): string {
  const text = typeof value === "string" ? value : value === undefined || value === null ? "" : String(value);
  const oneLine = text.replace(/\s+/g, " ").trim();
  return oneLine.length > max ? `${oneLine.slice(0, max - 1)}…` : oneLine;
}
