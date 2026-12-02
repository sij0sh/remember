#!/usr/bin/env node
/**
 * Detached journal curator: one bounded Pi SDK run that turns recorded evidence into
 * curated journal_note / journal_asset tool results.
 *
 * "A vanilla Pi harness minus what the curator needs": a bare ResourceLoader (no skills,
 * prompts, themes, extensions or AGENTS.md discovery), noTools: "all", two inline
 * customTools, and one prompt. Nothing is written into the analyzed repository - the only
 * persistent artifact is the Pi session JSONL, which lands in _journal/ so the raw
 * recording scan never sees it.
 *
 * Bounds: one prompt, a wall-clock abort, and tool-closure caps on calls and errors. There
 * is no maxTurns and no abortSignal option in Pi SDK v1.7.0, so the run is bounded here.
 *
 * Verified against @earendil-works/pi-coding-agent v1.7.0:
 * - ResourceLoader method set: dist/core/resource-loader.d.ts, matching examples/sdk/12-full-control.
 * - createAgentSession options: dist/core/sdk.d.ts - no systemPrompt, maxTurns or abortSignal, and
 *   `model` is a Model object from ModelRuntime.getModel(provider, id).
 * - ModelRuntime.create takes authPath/modelsPath, not agentDir (dist/core/sdk.js:85), so a moved
 *   PI_CODING_AGENT_DIR profile has to be named explicitly here.
 * - TypeBox is the `typebox` package (v1.3.27), a dependency of the Pi install, not @sinclair/typebox.
 * - A thrown Error inside execute() becomes isError:true: pi-agent-core agent-loop.js
 *   executePreparedToolCall catches and returns createErrorToolResult(...) with isError:true.
 * - PI_CODING_AGENT_SESSION_DIR is real, but only the pi CLI resolves it (--session-dir > env >
 *   sessionDir setting, dist/main.js); createAgentSession never reads it. This runner reads the same
 *   name in parseArgs and passes the directory through SessionManager.create(cwd, sessionDir), so a
 *   curator session lands where the CLI would put it.
 */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync, realpathSync, statSync, unlinkSync } from "node:fs";
import { createRequire } from "node:module";
import { homedir } from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const MAX_CALLS = 8;
const MAX_ERRORS = 2;
const MAX_BODY_BYTES = 8192;
const CITE_RE = /^[A-Za-z0-9][A-Za-z0-9_-]*@\d+(?:\.\d+)?#[0-9a-f]{12}$/;
const SHA_RE = /^[0-9a-f]{40}$/;
const NAME_RE = /^[a-z0-9][a-z0-9-]*$/;
const NOTE_KINDS = ["scar", "invariant", "decision", "quirk"];
const ASSET_KINDS = ["guide", "runbook", "micro_skill"];
const THINKING = ["off", "minimal", "low", "medium", "high", "xhigh", "max"];

const SYSTEM_PROMPT = [
  "You are a detached memory curator for one repository.",
  "",
  "The user message is a JSON evidence packet: the operation, the goal or target, the paths",
  "and errors that were searched, the HEAD commit, the curated notes and assets that already",
  "exist, and the raw evidence leads the request actually surfaced.",
  "",
  "Your job: read the evidence and record only what it proves, with two tools.",
  "",
  "- journal_note: a reusable rule, trap or decision (kind scar | invariant | decision | quirk).",
  "  A scar needs at least one source cite. Never invent a cite, a SHA or a path.",
  "- journal_asset: an operational guide or runbook (kind guide | runbook | micro_skill) whose",
  "  body is usable without the transcript. Keep it under 8 KiB.",
  "",
  "Rules:",
  "- Cite only refs and SHAs that appear in the packet. If you cannot cite it, do not record it.",
  "- Evidence is not a verdict: say what was observed, not what you assume.",
  "- To retire an entry, emit a tombstone (invalidate:true on a note, deprecate:true on an",
  "  asset) with supersedes set to the retired cite. You cannot delete, only append.",
  "- If nothing in the packet is worth recording, reply with one short sentence, no tool call.",
  "- Be terse. One or two calls is a good run.",
].join("\n");

function parseArgs(argv) {
  const out = { repo: process.cwd(), packet: null, model: "commandcode/deepseek/deepseek-v4.1-flash",
    thinking: "low", timeout: 60, sessionDir: process.env.PI_CODING_AGENT_SESSION_DIR || null };
  const flags = { "--repo": "repo", "--packet": "packet", "--model": "model", "--thinking": "thinking",
    "--timeout": "timeout", "--session-dir": "sessionDir" };
  for (let i = 0; i < argv.length; i += 1) {
    const key = flags[argv[i]];
    if (key && i + 1 < argv.length) {
      out[key] = argv[i + 1];
      i += 1;
    }
  }
  out.timeout = Math.max(1, Number(out.timeout) || 60);
  if (!THINKING.includes(out.thinking)) out.thinking = "low";
  return out;
}

function readdirSorted(dir) {
  try {
    return readdirSync(dir).sort((a, b) => b.localeCompare(a, undefined, { numeric: true }));
  } catch {
    return [];
  }
}

/** Locate the Pi SDK without a package.json or node_modules in this skill. */
function packageRoot() {
  const candidates = [];
  if (process.env.PI_PACKAGE_DIR) {
    candidates.push(process.env.PI_PACKAGE_DIR);
    candidates.push(path.join(process.env.PI_PACKAGE_DIR, "node_modules", "@earendil-works",
      "pi-coding-agent"));
  }
  try {
    const binary = execFileSync(process.platform === "win32" ? "where" : "which", ["pi"],
      { encoding: "utf8" }).split("\n")[0].trim();
    if (binary) {
      let dir = path.dirname(realpathSync(binary));
      for (let i = 0; i < 6; i += 1) {
        candidates.push(path.join(dir, "node_modules", "@earendil-works", "pi-coding-agent"));
        dir = path.dirname(dir);
      }
    }
  } catch { /* no pi on PATH: fall through to the installed releases below. */ }
  const releases = path.join(homedir(), ".pi", "agent", "install", "releases");
  for (const version of readdirSorted(releases)) {
    candidates.push(path.join(releases, version, "node_modules", "@earendil-works", "pi-coding-agent"));
  }
  for (const candidate of candidates) {
    if (existsSync(path.join(candidate, "package.json"))) return candidate;
  }
  return null;
}

async function loadSdk() {
  const root = packageRoot();
  if (!root) throw new Error("Pi SDK not found: set PI_PACKAGE_DIR or install the Pi package");
  const sdk = await import(pathToFileURL(path.join(root, "dist", "index.js")).href);
  // TypeBox is a dependency of the Pi package; resolve it from there, not from this script.
  const require = createRequire(path.join(root, "package.json"));
  const typebox = await import(pathToFileURL(require.resolve("typebox")).href);
  return { sdk, Type: typebox.Type || (typebox.default && typebox.default.Type) };
}

function git(repo, ...args) {
  return execFileSync("git", ["-C", repo, "-c", "core.quotePath=false", ...args],
    { encoding: "utf8" }).trim();
}

/** Shared identity: the Git common directory, so every worktree of one repo agrees. */
function repoId(repo) {
  try {
    const out = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir");
    if (out) return realpathSync(out);
  } catch { /* not a Git checkout: the resolved path is the identity. */ }
  return realpathSync(repo);
}

function headSha(repo) {
  try {
    return git(repo, "rev-parse", "HEAD") || null;
  } catch {
    return null;
  }
}

/** Repo-relative POSIX path confined to the repository, or null when it escapes. */
function normalize(repo, value) {
  if (typeof value !== "string" || !value.trim()) return null;
  const root = realpathSync(repo);
  const full = path.resolve(root, value.trim());
  const relative = path.relative(root, full);
  if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) return null;
  return relative.split(path.sep).join("/");
}

function sha256File(repo, relative) {
  return createHash("sha256").update(readFileSync(path.join(repo, relative))).digest("hex");
}

function text(value, min, max, label) {
  const trimmed = typeof value === "string" ? value.trim() : "";
  if (trimmed.length < min || trimmed.length > max) {
    throw new Error(label + " must be " + min + "-" + max + " characters");
  }
  return trimmed;
}

function cites(values, label) {
  const list = Array.isArray(values) ? values : [];
  for (const value of list) {
    if (!CITE_RE.test(value) && !SHA_RE.test(value)) {
      throw new Error(label + " must be cite tokens (id@line#hash) or full 40-hex SHAs; got "
        + String(value).slice(0, 80));
    }
  }
  return [...new Set(list)];
}

/** Bound paths plus their live digests; a tombstone may name paths that no longer exist. */
function boundPaths(repo, values, allowMissing) {
  const list = Array.isArray(values) ? values : [];
  const digests = {};
  const names = [];
  for (const value of list) {
    const relative = normalize(repo, value);
    if (!relative) {
      throw new Error("bound_paths must stay inside the repository: " + String(value).slice(0, 120));
    }
    if (names.indexOf(relative) === -1) names.push(relative);
    const full = path.join(repo, relative);
    if (!allowMissing) {
      if (!existsSync(full) || !statSync(full).isFile()) {
        throw new Error("bound_paths names a missing file: " + relative);
      }
      digests[relative] = sha256File(repo, relative);
    } else if (existsSync(full) && statSync(full).isFile()) {
      digests[relative] = sha256File(repo, relative);
    }
  }
  return { paths: names, digests };
}

function checkSupersedes(value) {
  if (value === undefined || value === null || value === "") return undefined;
  if (!CITE_RE.test(value)) throw new Error("supersedes must be a cite token (id@line#hash)");
  return value;
}

export function buildTools({ defineTool, Type, repo, identity, head }) {
  const stamp = (schema, digests, extra) => Object.assign({
    schema, repo_id: identity, head_sha: head, bound_path_digests: digests,
    created_at: new Date().toISOString(),
  }, extra || {});
  const result = (label, details) => ({
    content: [{ type: "text", text: JSON.stringify({ stored: label, schema: details.schema }) }],
    details,
  });

  const journalNote = defineTool({
    name: "journal_note",
    label: "Record a curated note",
    description: "Record one reusable scar, invariant, decision or quirk with proof and provenance. "
      + "Set supersedes to retire an earlier note; invalidate:true makes this row itself a tombstone.",
    parameters: Type.Object({
      kind: Type.Union(NOTE_KINDS.map((kind) => Type.Literal(kind))),
      title: Type.String({ description: "Scannable headline, 1-80 characters" }),
      summary: Type.String({ description: "One or two line hook, 1-240 characters" }),
      rule: Type.String({ description: "The reusable constraint or pattern" }),
      proof: Type.String({ description: "What was observed that backs the rule" }),
      trap: Type.Optional(Type.String({ description: "The wrong turn or gotcha to avoid" })),
      bound_paths: Type.Array(Type.String(), { description: "Repository-relative files this note binds to" }),
      source_cites: Type.Array(Type.String(), { description: "Cite tokens or full SHAs quoted from the packet" }),
      supersedes: Type.Optional(Type.String({ description: "Cite token of the note this replaces" })),
      invalidate: Type.Optional(Type.Boolean({ description: "Retire this note and its supersedes target" })),
    }),
    async execute(_id, params) {
      const tombstone = params.invalidate === true;
      const supersedes = checkSupersedes(params.supersedes);
      if (tombstone && !supersedes) throw new Error("invalidate requires supersedes (the cite to retire)");
      const kind = params.kind;
      // Bounded synthesis fields: one runaway title or rule floods every later recall row.
      text(params.title, 1, 80, "title");
      text(params.summary, 1, 240, "summary");
      text(params.rule, 1, 4000, "rule");
      text(params.proof, 1, 4000, "proof");
      const bound = boundPaths(repo, params.bound_paths, tombstone);
      if (!tombstone && !bound.paths.length && kind !== "quirk") {
        throw new Error("bound_paths must name at least one repository file unless kind is quirk");
      }
      const source = cites(params.source_cites, "source_cites");
      if (!tombstone && kind === "scar" && !source.length) {
        throw new Error("a scar needs at least one source cite");
      }
      return result(supersedes ? kind + " (supersedes " + supersedes + ")" : kind,
        stamp("journal_note/v1", bound.digests));
    },
  });

  const journalAsset = defineTool({
    name: "journal_asset",
    label: "Record a curated asset",
    description: "Record one operational guide, runbook or micro_skill entrypoint with a load "
      + "condition and a body usable without the transcript. deprecate:true retires an earlier asset.",
    parameters: Type.Object({
      kind: Type.Union(ASSET_KINDS.map((kind) => Type.Literal(kind))),
      name: Type.String({ description: "Kebab-case identifier, 1-80 characters" }),
      trigger_when: Type.String({ description: "When an agent should load this, 1-160 characters" }),
      summary: Type.String({ description: "Index summary, 1-240 characters" }),
      body: Type.String({ description: "Full guide or runbook text, at most 8192 bytes" }),
      entrypoint: Type.Optional(Type.String({ description: "Repository-relative script; micro_skill only" })),
      bound_paths: Type.Array(Type.String(), { description: "Repository-relative files this asset covers" }),
      source_cites: Type.Array(Type.String(), { description: "Cite tokens or full SHAs quoted from the packet" }),
      supersedes: Type.Optional(Type.String({ description: "Cite token of the asset this replaces" })),
      deprecate: Type.Optional(Type.Boolean({ description: "Retire this asset and its supersedes target" })),
    }),
    async execute(_id, params) {
      const tombstone = params.deprecate === true;
      const supersedes = checkSupersedes(params.supersedes);
      if (tombstone && !supersedes) throw new Error("deprecate requires supersedes (the cite to retire)");
      const kind = params.kind;
      const name = text(params.name, 1, 80, "name");
      if (!NAME_RE.test(name)) {
        throw new Error("name must be kebab-case: lowercase letters, digits and dashes");
      }
      text(params.trigger_when, 1, 160, "trigger_when");
      text(params.summary, 1, 240, "summary");
      const body = String(params.body || "");
      if (Buffer.byteLength(body, "utf8") > MAX_BODY_BYTES) {
        throw new Error("body must be at most " + MAX_BODY_BYTES + " UTF-8 bytes");
      }
      if (!body.trim()) throw new Error("body must not be empty");
      const bound = boundPaths(repo, params.bound_paths, tombstone);
      const source = cites(params.source_cites, "source_cites");
      if (!tombstone && kind === "runbook" && !source.length) {
        throw new Error("a runbook needs at least one source cite");
      }
      const extra = {};
      if (kind === "micro_skill" && !tombstone) {
        const entrypoint = normalize(repo, params.entrypoint);
        if (!entrypoint) throw new Error("micro_skill requires an entrypoint inside the repository");
        const full = path.join(repo, entrypoint);
        if (!existsSync(full) || !statSync(full).isFile()) {
          throw new Error("entrypoint is missing: " + entrypoint);
        }
        // v1 stores the digest only; it never writes a script into the repository.
        extra.entrypoint_sha256 = sha256File(repo, entrypoint);
      }
      return result(supersedes ? kind + " (supersedes " + supersedes + ")" : kind,
        stamp("journal_asset/v1", bound.digests, extra));
    },
  });

  return [journalNote, journalAsset];
}

/** Everything the curator could discover is empty on purpose: this is a vanilla harness. */
function bareResourceLoader(createExtensionRuntime, prompt) {
  return {
    getExtensions: () => ({ extensions: [], errors: [], runtime: createExtensionRuntime() }),
    getSkills: () => ({ skills: [], diagnostics: [] }),
    getPrompts: () => ({ prompts: [], diagnostics: [] }),
    getThemes: () => ({ themes: [], diagnostics: [] }),
    getAgentsFiles: () => ({ agentsFiles: [] }),
    getSystemPrompt: () => prompt,
    getSystemPromptSource: () => undefined,
    getAppendSystemPrompt: () => [],
    getAppendSystemPromptSources: () => [],
    extendResources: () => {},
    reload: async () => {},
  };
}

/** Curator sessions sit under _journal/ so a raw recording scan never sees them. */
function sessionDir(repo, given) {
  if (given) return given;
  const slug = "--" + path.resolve(repo).replace(/^[/\\]/, "").replace(/[/\\:]/g, "-") + "--";
  return path.join(homedir(), ".pi", "agent", "sessions", "_journal", slug);
}

export async function main(argv = process.argv.slice(2)) {
  const options = parseArgs(argv);
  if (!options.packet || !existsSync(options.packet)) {
    throw new Error("--packet is required and must name an existing JSON file");
  }
  const packet = JSON.parse(readFileSync(options.packet, "utf8"));
  const repo = realpathSync(options.repo);
  const identity = repoId(repo);
  const head = headSha(repo);
  const { sdk, Type } = await loadSdk();
  const { createAgentSession, createExtensionRuntime, defineTool, getAgentDir, ModelRuntime, SessionManager,
    SettingsManager } = sdk;

  // ModelRuntime.create takes credential paths, not an agentDir (dist/core/sdk.js:85).
  const agentDir = getAgentDir();
  const modelRuntime = await ModelRuntime.create({ authPath: path.join(agentDir, "auth.json"),
    modelsPath: path.join(agentDir, "models.json"), allowModelNetwork: false });
  const slash = String(options.model).indexOf("/");
  if (slash < 1) throw new Error("model must be <provider>/<id>; got " + options.model);
  const model = modelRuntime.getModel(String(options.model).slice(0, slash),
    String(options.model).slice(slash + 1));
  if (!model) throw new Error("model not available in models.json: " + options.model);

  const state = { calls: 0, errors: 0, aborted: false };
  // Tool-closure caps: no maxTurns option exists, so the budget lives in the tools themselves.
  const guarded = buildTools({ defineTool, Type, repo, identity, head }).map((tool) => Object.assign({}, tool, {
    async execute(...args) {
      if (state.aborted) throw new Error("curator run is already aborted");
      if (state.calls >= MAX_CALLS) {
        state.aborted = true;
        throw new Error("curator call budget exhausted (" + MAX_CALLS + "); stop recording");
      }
      state.calls += 1;
      try {
        return await tool.execute(...args);
      } catch (error) {
        state.errors += 1;
        if (state.errors > MAX_ERRORS) {
          state.aborted = true;
          throw new Error("too many rejected curator calls; stopping: " + error.message);
        }
        throw error;
      }
    },
  }));

  const { session } = await createAgentSession({
    cwd: repo,
    agentDir,
    modelRuntime,
    model,
    thinkingLevel: options.thinking,
    noTools: "all",
    tools: guarded.map((tool) => tool.name),
    customTools: guarded,
    resourceLoader: bareResourceLoader(createExtensionRuntime, SYSTEM_PROMPT),
    // The env override is documented but unused on the SDK path; pass the directory directly.
    sessionManager: SessionManager.create(repo, sessionDir(repo, options.sessionDir)),
    settingsManager: SettingsManager.inMemory({ compaction: { enabled: false },
      retry: { enabled: true, maxRetries: 1 } }),
  });

  const timer = setTimeout(() => {
    state.aborted = true;
    session.abort().catch(() => {});
  }, options.timeout * 1000);
  const topic = typeof packet.goal === "string" && packet.goal ? packet.goal : "this repository";
  try {
    await session.prompt("Curate " + topic + ". Packet:\n" + JSON.stringify(packet));
  } finally {
    clearTimeout(timer);
    session.dispose();
    try {
      unlinkSync(options.packet);
    } catch { /* the packet may already be gone; cleanup is best effort. */ }
  }
  return { calls: state.calls, errors: state.errors, aborted: state.aborted,
    repo_id: identity, head_sha: head };
}

const invoked = process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href;
if (invoked) {
  main().then((summary) => {
    process.stdout.write(JSON.stringify(summary) + "\n");
  }).catch((error) => {
    process.stderr.write("curate: " + (error && error.message ? error.message : error) + "\n");
    process.exitCode = 1;
  });
}
