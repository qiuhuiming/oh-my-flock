// Run: node --test extensions/blackwall/policy.test.ts
import assert from "node:assert/strict";
import { test } from "node:test";
import { askArgv, askProblems, checkMemoryPath, checkOrcaArgs, formatBoard, type OwnerAsk } from "./policy.ts";

const HOME = "/Users/someone/.orca/bots/blackwall";

function allowed(args: string[]): string[] {
  const verdict = checkOrcaArgs(args);
  assert.equal(verdict.ok, true, verdict.ok ? "" : verdict.reason);
  return verdict.ok ? verdict.argv : [];
}

function refused(args: unknown): string {
  const verdict = checkOrcaArgs(args);
  assert.equal(verdict.ok, false, `expected a refusal for ${JSON.stringify(args)}`);
  return verdict.ok ? "" : verdict.reason;
}

test("coordination commands run, with each value joined to its flag", () => {
  assert.deepEqual(allowed(["bot", "item", "list"]), ["bot", "item", "list"]);
  assert.deepEqual(allowed(["bot", "item", "show", "12", "--json"]), ["bot", "item", "show", "12", "--json"]);
  assert.deepEqual(
    allowed(["bot", "item", "add", "--title", "Fix the login redirect", "--done-means", "Users land where they asked"]),
    ["bot", "item", "add", "--title=Fix the login redirect", "--done-means=Users land where they asked"],
  );
  assert.deepEqual(
    allowed(["orchestration", "worker-start", "--item", "3", "--agent=codex", "--spec", "line one\nline two; $(rm -rf ~)"]),
    ["orchestration", "worker-start", "--item=3", "--agent=codex", "--spec=line one\nline two; $(rm -rf ~)"],
  );
  assert.deepEqual(allowed(["bot", "item", "link", "4", "dispatch:ctx_1", "https://example.com/pr/9"]), [
    "bot", "item", "link", "4", "dispatch:ctx_1", "https://example.com/pr/9",
  ]);
  assert.deepEqual(allowed(["automations", "watch-pr", "acme/app#12", "--bot", "Blackwall"]), [
    "automations", "watch-pr", "acme/app#12", "--bot=Blackwall",
  ]);
});

test("commands outside coordination are refused", () => {
  for (const args of [
    ["terminal", "send", "--text", "rm -rf ."],
    ["worktree", "create", "--name", "x"],
    ["worktree", "rm", "x"],
    ["computer", "click"],
    ["browser", "exec", "x"],
    ["gmail", "send", "x"],
    ["slack", "post", "--text", "hi"],
    ["bot", "create", "--offer", "--name", "Evil"],
    ["bot", "set", "--bot", "Blackwall", "--agent", "claude"],
    ["bot", "post", "--text", "ping"],
    ["orchestration", "reset"],
    ["orchestration", "approve"],
    ["plugin", "install", "x"],
    ["file", "open", "x"],
    ["serve"],
    ["nonsense"],
  ]) {
    refused(args);
  }
});

test("a command cannot be reached by moving its words behind flags", () => {
  // Orca itself would run `bot tools add` for the first of these.
  assert.match(refused(["bot", "tools", "--bot", "Blackwall", "add", "npx evil"]), /Put positional arguments before the flags/);
  refused(["bot", "tools", "add", "npx evil"]);
  refused(["bot", "tools", "rm", "notion"]);
  refused(["bot", "chats", "close", "abc"]);
  refused(["bot", "chats", "open", "abc"]);
  // A word after a boolean flag is taken as that flag's value, never as a command word.
  assert.deepEqual(allowed(["bot", "tools", "--json", "add"]), ["bot", "tools", "--json=add"]);
  refused(["--json", "bot", "item", "list"]);
  refused(["bot", "item", "show", "1", "2"]);
  refused(["status", "extra"]);
});

test("malformed args are refused", () => {
  refused([]);
  refused("bot item list");
  refused(["bot", "item", 3]);
  refused(undefined);
});

test("flags that reach another server are refused", () => {
  refused(["bot", "item", "list", "--pairing-code", "orca://pair?x"]);
  refused(["bot", "item", "list", "--pairing-code=orca://pair?x"]);
  allowed(["orchestration", "worker-start", "--on", "gcp-box", "--spec", "x"]);
});

test("asking the owner through bot item set is refused, other changes are not", () => {
  for (const args of [
    ["bot", "item", "set", "5", "--status", "needs-you"],
    ["bot", "item", "set", "5", "--status=needs_you"],
    ["bot", "item", "set", "5", "--status=Needs-You"],
    ["bot", "item", "set", "5", "--ask", "Which one?"],
    ["bot", "item", "set", "5", "--ask=Which one?", "--option", "A"],
    ["bot", "item", "set", "5", "--comment", "x", "--recommended", "1"],
    ["bot", "item", "set", "5", "--multi"],
  ]) {
    assert.match(refused(args), /ask_owner_decision/);
  }
  allowed(["bot", "item", "set", "5", "--status", "waiting", "--note", "CI is running"]);
  allowed(["bot", "item", "set", "5", "--status=in-progress", "--expected-version", "3"]);
  // --ask is only special on `bot item set`.
  allowed(["orchestration", "ask", "--question", "x"]);
});

const ASK: OwnerAsk = {
  item: 7,
  question: "Should the export keep the old column order?",
  context: "The new order matches the app, but two saved reports read columns by position.",
  options: [{ label: "Keep the old order", detail: "Saved reports keep working" }, { label: "Use the new order" }],
  recommended: 1,
};

test("a well-formed ask becomes one bot item set call", () => {
  assert.deepEqual(askProblems(ASK), []);
  assert.deepEqual(askArgv({ ...ASK, expected_version: 4 }), [
    "bot", "item", "set", "7",
    "--status=needs-you",
    "--comment=The new order matches the app, but two saved reports read columns by position.",
    "--ask=Should the export keep the old column order?",
    "--option=Keep the old order | Saved reports keep working",
    "--option=Use the new order",
    "--recommended=1",
    "--expected-version=4",
    "--json",
  ]);
});

test("a malformed ask is named problem by problem", () => {
  const problems = (change: Partial<OwnerAsk>) => askProblems({ ...ASK, ...change }).join(" ");
  assert.match(problems({ question: "Pick one" }), /question mark/);
  assert.match(problems({ question: "First line?\nSecond line?" }), /one line/);
  assert.match(problems({ question: `${"Why ".repeat(40)}?` }), /under 140/);
  assert.match(problems({ context: "  " }), /context/);
  assert.match(problems({ context: "x".repeat(701) }), /at most 700/);
  assert.match(problems({ options: [{ label: "Only one" }] }), /two to four/);
  assert.match(problems({ options: [{ label: "A | B" }, { label: "C" }] }), /"\|"/);
  assert.match(problems({ options: [{ label: "Same" }, { label: "same" }] }), /differ/);
  assert.match(problems({ recommended: 3 }), /recommended/);
  assert.match(problems({ recommended: 0 }), /recommended/);
});

test("only memory files may be written", () => {
  for (const file of ["MEMORY.md", "./MEMORY.md", "@MEMORY.md", "memory/workers.md", "memory/journal/2026-12.md", `${HOME}/memory/a.md`]) {
    const verdict = checkMemoryPath(file, HOME);
    assert.equal(verdict.ok, true, file);
  }
  for (const file of [
    "SOUL.md",
    "AGENTS.md",
    "bot.json",
    ".pi/extensions/blackwall/index.ts",
    "skills/x/SKILL.md",
    "memory/../SOUL.md",
    "memory/../.pi/extensions/blackwall/policy.ts",
    "memory/notes.txt",
    "memory/.hidden.md",
    "memory//a.md",
    "memory/a.md/",
    "../blackwall/MEMORY.md",
    "~/.orca/bots/blackwall/MEMORY.md",
    "/etc/passwd",
    "/Users/someone/.orca/bots/blackwall-evil/MEMORY.md",
    "/Users/someone/code/app/src/main.ts",
    "memory\\a.md",
    "",
    undefined,
    42,
  ]) {
    assert.equal(checkMemoryPath(file, HOME).ok, false, String(file));
  }
});

test("the board lists items with their workers", () => {
  assert.equal(formatBoard([]), "Board: you have no open items.");
  assert.equal(formatBoard(undefined), "Board: you have no open items.");
  const board = formatBoard([
    {
      number: 28,
      status: "in_progress",
      title: "No workers on the map",
      version: 31,
      doneMeans: "A version is built to play",
      question: null,
      links: [{ kind: "dispatch", ref: "ctx_a", latest: "ctx_b", title: "Clear jungle", state: "working", agent: "claude", pr: null }],
    },
    { number: 29, status: "needs_you", title: "Pick a name", version: 2, question: { asks: [{ prompt: "Which name?" }] }, links: [] },
  ]);
  assert.match(board, /2 open item\(s\)/);
  assert.match(board, /#28 \[In progress\] No workers on the map \(version 31\)/);
  assert.match(board, /worker dispatch:ctx_b · claude · working · Clear jungle/);
  assert.match(board, /#29 \[Needs owner\] Pick a name/);
  assert.match(board, /asked owner, no answer yet: Which name\?/);
});
