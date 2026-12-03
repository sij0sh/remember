# Architecture

Status: draft, inferred from source. Confirm before relying on it.

`remember.py` is a thin entrypoint: it puts `scripts/` on `sys.path` and calls `helper.ops.runtime.main`.
Every command rebuilds one in-memory SQLite database from source, Git and recordings, answers, then drops
it. The only persisted state is one graph snapshot per repository and graph provider in the cache.

## Flow

1. `ops/operations.py` declares each CLI operation; `ops/runtime.py` parses, plans and routes it.
2. `query/providers.py` loads only the providers a request names; `query/catalog.py` orders them.
3. `query/engine.py` builds the disposable SQLite connection from `Input` rows.
4. `core/envelope.py` adds coverage and clipping; `core/delivery.py` pages and byte-fits output.
5. `core/continuations.py` encodes a re-run descriptor. Nothing is written to the analyzed repository.
6. `ops/checkpoint.py` emits retcon's `CuratedCheckpoint` v2 unpaged to stdout (no envelope).

## Packages (`scripts/helper/`)

Imports point down only; `tests/test_layout.py` enforces it.

| Package | May import | Role |
|---|---|---|
| `core/` | nothing | Paths, hashing, deadlines, options, envelope, delivery, continuations |
| `ingest/` | core | Find, decode and scan harness recordings; row schemas; cites |
| `git/` | core | Read-only Git resolution, commit/command parsing, file history |
| `graph/` | core | `GraphProvider` protocol, snapshot store, built-in and external producers |
| `facts/` | core, ingest, git, graph | Typed recorded facts, edit hunks, episodes, worktree files |
| `query/` | all above | Table catalog, lazy providers, SQLite engine |
| `ops/` | all above | CLI operations and evidence recipes |

## Graph providers

`graph/protocol.py` defines `GraphProvider` (`name`, `root`, `path`, `snapshot()`, `load()`,
`freshness()`) and `validate_snapshot_body()`. remember always captures source (ignore rules, caps,
digests); a provider only turns the capture into `nodes`, `edges`, `gaps`, `coverage`.

- `BuiltinGraphProvider`: tree-sitter / Python ast producer (default).
- `SubprocessGraphProvider`: `--graph-cmd CMD` or `$REMEMBER_GRAPH_CMD` (`$REMEMBER_GRAPH_ID` adds a
  cache key). Runs CMD in the repo root with a JSON request on stdin (`root`, `files[{path, digest,
  state, size}]`, `inventory`, `git`); stdout is `{nodes, edges, gaps, coverage[, producer]}`. Missing
  capabilities belong in `gaps`. Bad exit, timeout or invalid snapshot exits 2; no fallback.
  Snapshots are cached per command in a separate workspace.

## Invariants

- Runtime code is Python 3.11+ standard library only. Tree-sitter parsers are optional extras pinned in
  `requirements.txt`; when one is missing the graph reports `parser_unavailable`, never a silent gap.
- Nothing is written into an analyzed repository. The cache lives under `$XDG_CACHE_HOME/remember`.
- Recordings are untrusted data: text stays in the source file and results carry refs, coverage and gaps.
- Static edges are possible links; tests are candidates and are never executed.
- Each view reports `leads_found`, `none_found_in_scanned_scope`, `not_searched` or `unavailable`.
- Layer 1 only: deterministic evidence, no LLM calls, no Node. Curation/session execution belong to Layer 3
  consumers (old code at tag `archive/pre-journal-split`); retcon (Layer 2) consumes `checkpoint`.
- `tests/schemas/curated-checkpoint.v2.json` is a byte copy of retcon's schema; update both together.
