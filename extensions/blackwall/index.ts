// Blackwall: a Pi extension that turns an Orca bot into a coordinator that cannot do the work itself.
//
// It removes the shell and code edits, leaves one `orca` tool that runs only coordination
// commands, makes asking the owner a typed call, and shows the open items at the start of each run.
// Install it in the bot's home (.pi/extensions/blackwall/), so it loads for that bot only.
import * as fs from "node:fs";
import * as path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import {
  ACTIVE_TOOLS,
  ASK_LIMITS,
  askArgv,
  askProblems,
  checkMemoryPath,
  checkOrcaArgs,
  clip,
  formatBoard,
  type OwnerAsk,
} from "./policy.ts";

const ORCA_TIMEOUT_MS = 120_000;
const BOARD_TIMEOUT_MS = 15_000;
const MAX_OUTPUT_CHARS = 24_000;

export default function blackwall(pi: ExtensionAPI) {
  const home = process.cwd();
  const orcaCommand = process.env.ORCA_CLI_COMMAND || "orca";
  const allowed = new Set(ACTIVE_TOOLS);

  const runOrca = (argv: string[], signal?: AbortSignal, timeout = ORCA_TIMEOUT_MS) =>
    pi.exec(orcaCommand, argv, { signal, timeout, cwd: home });

  pi.registerTool({
    name: "orca",
    label: "Orca",
    description:
      "Run one Orca CLI coordination command, without a shell. `args` is the list of words after `orca`: " +
      'the command, then its flags, for example ["bot", "item", "show", "12"] or ' +
      '["orchestration", "worker-start", "--item", "12", "--spec", "Fix the login redirect…"]. ' +
      "Each flag value is one list entry, written as it is, with no shell quotes.",
    promptSnippet: "Run one Orca coordination command (items, workers, mail, waits) from a list of arguments",
    promptGuidelines: [
      'You have no shell. Wherever your instructions show an `orca …` command line, call the orca tool with the same words as separate args, for example args ["bot", "item", "add", "--title", "Fix the login redirect", "--done-means", "Users land on the page they asked for"]. Never add shell quotes or `"${ORCA_CLI_COMMAND:-orca}"`.',
      "The orca tool runs coordination commands only: bot item, bot reply, bot work, bot memory forget, orchestration, automations, and read-only listings. Hand everything else (code, git, gh, builds, tests, browsers, other services) to a worker with orca orchestration worker-start.",
      "Use ask_owner_decision whenever your owner has to decide something; the orca tool refuses --ask and --status needs-you.",
      "write and edit work only on MEMORY.md and memory/<topic>.md in your home.",
    ],
    parameters: Type.Object({
      args: Type.Array(Type.String(), {
        minItems: 1,
        description: 'Words after `orca`, one per entry: ["bot", "item", "list", "--json"].',
      }),
    }),
    async execute(_toolCallId, params, signal) {
      const call = checkOrcaArgs(params.args);
      if (!call.ok) throw new Error(call.reason);
      const result = await runOrca(call.argv, signal);
      const output = [result.stdout.trim(), result.code === 0 ? "" : result.stderr.trim()].filter(Boolean).join("\n");
      const shown =
        output.length > MAX_OUTPUT_CHARS
          ? `${output.slice(0, MAX_OUTPUT_CHARS)}\n… (${output.length - MAX_OUTPUT_CHARS} more characters cut; ask for less, for example with --limit)`
          : output;
      if (result.code !== 0) {
        return {
          content: [{ type: "text", text: shown || `orca ${call.command} failed with exit code ${result.code}.` }],
          details: { command: call.command, code: result.code },
          isError: true,
        };
      }
      return {
        content: [{ type: "text", text: shown || "(no output)" }],
        details: { command: call.command, code: 0 },
      };
    },
  });

  pi.registerTool({
    name: "ask_owner_decision",
    label: "Ask owner",
    description:
      "Put one decision in front of your owner: sets the item to Needs you with a one-line question, " +
      "the context they need, two to four options and the one you recommend. Their answer arrives later as item mail. " +
      "Add the item first if this decision has none.",
    promptSnippet: "Ask your owner to decide something on an item, with options and your recommendation",
    promptGuidelines: [
      "Call ask_owner_decision only for a decision that is your owner's to make and that you cannot settle from their request, your memory, or the project's own docs. Routine progress and finished work go on the item as a comment or status, not to your owner as a question.",
      "After ask_owner_decision, keep other work for that item moving where it does not depend on the answer.",
    ],
    parameters: Type.Object({
      item: Type.Integer({ minimum: 1, description: "Number of the item the decision is about." }),
      question: Type.String({
        description: `One line under ${ASK_LIMITS.question} characters ending in "?". One decision, in plain words, no IDs or hashes.`,
      }),
      context: Type.String({
        description: `What your owner needs to know to decide: a few short lines, at most ${ASK_LIMITS.context} characters. Link a report for more.`,
      }),
      options: Type.Array(
        Type.Object({
          label: Type.String({ description: `The choice, at most ${ASK_LIMITS.label} characters.` }),
          detail: Type.Optional(
            Type.String({ description: `What picking it means, at most ${ASK_LIMITS.detail} characters.` }),
          ),
        }),
        { minItems: 2, maxItems: 4, description: "Two to four choices. Your owner may still answer in their own words." },
      ),
      recommended: Type.Integer({ minimum: 1, description: "Number of the option you would pick, counting from 1." }),
      expected_version: Type.Optional(
        Type.Integer({ minimum: 1, description: "The item's version when you read it. The ask is refused if the item changed since." }),
      ),
    }),
    async execute(_toolCallId, params, signal) {
      const ask = params as OwnerAsk;
      const problems = askProblems(ask);
      if (problems.length > 0) throw new Error(`Fix the ask and call again:\n- ${problems.join("\n- ")}`);

      const result = await runOrca(askArgv(ask), signal);
      const reply = parseJson(result.stdout);
      if (result.code !== 0 || !reply?.ok) {
        const message = reply?.error?.message ?? (result.stderr.trim() || result.stdout.trim() || `exit code ${result.code}`);
        throw new Error(`The question was not posted: ${message}`);
      }
      const item = reply.result?.item ?? {};
      const advice = reply.result?.advice;
      const lines = [
        `Asked your owner on item #${item.number ?? ask.item} (now version ${item.version ?? "?"}). Their answer arrives as item mail.`,
        ...(advice ? [`Orca's tip: ${typeof advice === "string" ? advice : JSON.stringify(advice)}`] : []),
      ];
      return {
        content: [{ type: "text", text: lines.join("\n") }],
        details: { item: item.number ?? ask.item, version: item.version },
      };
    },
  });

  const applyTools = () => pi.setActiveTools(ACTIVE_TOOLS);
  pi.on("session_start", async () => {
    applyTools();
  });

  // The allowlist proper: this also stops tools that are reached without being active.
  pi.on("tool_call", async (event) => {
    const name = event.toolName;
    if (!allowed.has(name)) {
      return {
        block: true,
        reason: `${name} is not available to you. You coordinate: run Orca commands with the orca tool and hand code, shell and file work to a worker (orca orchestration worker-start).`,
      };
    }
    if (name === "write" || name === "edit") {
      const verdict = checkMemoryTarget((event.input as { path?: unknown } | undefined)?.path, home);
      if (!verdict.ok) return { block: true, reason: verdict.reason };
    }
    return undefined;
  });

  pi.on("before_agent_start", async () => {
    applyTools();
    return {
      message: {
        customType: "blackwall-board",
        content: await readBoard(),
        display: false,
      },
    };
  });

  async function readBoard(): Promise<string> {
    try {
      const result = await runOrca(["bot", "item", "list", "--json"], undefined, BOARD_TIMEOUT_MS);
      const reply = parseJson(result.stdout);
      if (result.code !== 0 || !reply?.ok) {
        const why = reply?.error?.message ?? (result.stderr.trim() || `exit code ${result.code}`);
        return `Board: could not be read (${clip(why, 200)}). List your items with orca bot item list before you rely on what you remember.`;
      }
      return formatBoard(reply.result?.items);
    } catch (error) {
      return `Board: could not be read (${clip(String(error), 200)}). List your items with orca bot item list before you rely on what you remember.`;
    }
  }
}

/** The memory-path rule plus the file-system half of it: no symbolic link may lead elsewhere. */
function checkMemoryTarget(rawPath: unknown, home: string): { ok: true } | { ok: false; reason: string } {
  const verdict = checkMemoryPath(rawPath, home);
  if (!verdict.ok) return verdict;
  try {
    const realHome = fs.realpathSync(home);
    const parts = verdict.relative.split("/");
    // Every part that already exists must be the real file or folder of that name, not a link.
    for (let depth = 1; depth <= parts.length; depth += 1) {
      const logical = path.join(realHome, ...parts.slice(0, depth));
      if (!fs.existsSync(logical) && !isLink(logical)) break;
      if (isLink(logical) || fs.realpathSync(logical) !== logical) {
        return { ok: false, reason: `${verdict.relative} goes through a symbolic link, so it is not written.` };
      }
    }
    return { ok: true };
  } catch (error) {
    return { ok: false, reason: `${verdict.relative} could not be checked (${clip(String(error), 120)}), so it is not written.` };
  }
}

function isLink(file: string): boolean {
  try {
    return fs.lstatSync(file).isSymbolicLink();
  } catch {
    return false;
  }
}

function parseJson(text: string): any {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}
