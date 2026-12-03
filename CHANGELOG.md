# Changelog

One entry per release. A release bumps `VERSION` and adds one entry here.

## [0.5.38] - unreleased

Schema-agnostic `custom_entries` table plus lazy Fact-Plugin protocol (zero subprocesses unless needed).

- `facts/custom_entries.py`: transient `custom_entries` table (one row per recorded harness `custom` event, full unclipped JSON `payload`); queryable via `json_extract(payload, ...)`; core never interprets opaque payloads.
- `facts/plugins.py`: lazy subprocess Fact-Plugins configured via `settings.json` `plugins`, `$REMEMBER_PLUGINS`, or repeatable `--plugin`; a plugin spawns only when a SQL query names one of its declared `tables` or `investigate`/`checkpoint` finds a matching `custom_types` entry. Strict failure (exit 2) on invocation, mirroring `SubprocessGraphProvider`.
- `query/catalog.py` / `query/providers.py` / `ops/runtime.py`: plugin table schemas feed SQLite planning, `plugin:<name>` providers, `load_plugins()` caching, and `describe` coverage; `query --plan` reports plugin ownership.
- `ops/investigate.py`: merges active plugin leads (`evidence='plugin:<name>'`, superseded/rejected suppressed) with embedded `packet.requests` guard.
- `ops/checkpoint.py` / `ops/runtime.py`: plugin `checkpoint_hints` (`files`, `verified_pitfalls`, `topics`) flow `investigate` → `checkpoint`; plugin pitfalls verified (paths exist, 0 commits since timestamp).
- `tests/test_custom_entries_and_plugins.py`: 6 tests (extraction, matching/laziness, table projection, lead merge, checkpoint hints, strict failure).

## [0.5.37] - unreleased

Antigravity evidence revival (stale `worq/fix-antigravity-evidence` ported to the packaged layout).

- `ingest/antigravity.py`: `SPAWN_FAILURE_RE` (`^Command failed to run: fork/exec`), strict ISO `TIMESTAMP_RE`, `EOF_NOTICE`; new `strip_timestamp_preamble()` (display-boundary only, raw preserved) and `command_evidence()` (first 15 preamble lines, timestamps/blanks skipped, stops at `Command output:`, spawn → `(None, True)`); `extract_exit_code()` kept as an alias; `command_result()` maps spawn to `failed` with `NULL` code (no invented code); `read_view()` pops a single EOF trailer (+ one blank separator), enforces `1<=start<=end<=total`, length and fully sequential per-line numbers; `ByteOffset` never `complete`.
- `ingest/reader.py`: stash tuple evidence pre-clip (`_ag_evidence`), pair via `command_result`, pop stash keys on all orphan paths with no leaks; positional pairing, tight-budget extraction, and background/`unknown` semantics unchanged.
- `facts/edit_hunks.py`: `shape(lines, deletion_anchors=True)` (default preserves pending-deletion neighbor behavior; `False` suppresses deletion-only anchors).
- `facts/file_observations.py`: argument-only `antigravity_edit_arguments` (`original is None`) stays `native_patch` and never replays from a newly complete same-lane read.
- `ops/signals.py` / `ops/investigate.py`: Antigravity-aware display-boundary preamble strip before `visible` collapse/empty-check/160-char budget; metadata-only fallback, empty exit-1 rule, `_REAL_ERROR` focus, and raw `visible_lines` context unchanged. No `message_segments.py` change.

## [0.5.36] - unreleased

Boundary refactor, Phase 3: `scripts/helper/` is an acyclic package DAG with a swappable source-graph producer.

- Packages: `core/` → `ingest/`, `git/`, `graph/` → `facts/` → `query/` → `ops/`; `tests/test_layout.py` fails on any upward import or stray top-level module. Entry is `helper.ops.runtime.main`. No compat shims.
- Path anchors in `core/paths.py`; `canonical`/`digest`/`canonical_path`/`git_exec`/`content_text`/`value_text` in `core/util.py`.
- Cycle/coupling breaks: `graph/classify.py` (`is_test`, `generated`), `graph/symbols.py` (parser half of `repo_files`), `facts/features.py` (`features`, `CORRECTION`), `probe` → `ingest/recording_scan`, `target_rows` → `ops/activity`, `get_graph`/`incomplete`/`table_rows` → `graph/queries`.
- `GraphProvider` protocol + `validate_snapshot_body()` (`graph/protocol.py`); `BuiltinGraphProvider`; new `SubprocessGraphProvider` via `--graph-cmd CMD` / `$REMEMBER_GRAPH_CMD` (strict: failures exit 2, no fallback; per-provider cache workspace). Built-in producer identity now hashes every producer module (adds `manifest_refs`, `python_roots`), so old cached snapshots rebuild once.
- `tests/test_graph_provider.py`: mirror-indexer parity across map/find/inspect/query/presets/checkpoint, caching/pinning, honest degradation, failure modes.

## [0.5.35] - unreleased

Boundary refactor, Phase 1: `remember` is Layer 1 only (deterministic evidence; no LLM, no Node).

- Removed: `journal.py`, `curate_trigger.py`, `scripts/curate.mjs`, their tests, `test_workflow_journals.py`, the `settings.json` `journal` block, `notes`/`assets` tables, `investigate --layer`, curated ranking tiers/`covered_by_note`, asset rows, curated `inspect` preflight, `scope.layers`/`scope.providers`/`scope.curation`, `_journal` discovery skip, `journal_*` unclipped `show`, and the `_engine` `workflow_*`/`recon_*` stubs. Archived at tag `archive/pre-journal-split`.
- New `checkpoint GOAL` operation (no `verified_invariants`; opt-in `verified_pitfalls` only): unpaged retcon `CuratedCheckpoint` v2 JSON on stdout (`remember.py checkpoint ... | retcon compile --cwd . --stdout`). Schema + retcon fixtures vendored in `tests/schemas/`; `tests/schema_check.py` validates from the schema itself.
- New `session_digests` table: one row per session with per-prompt-clipped `user_prompts` (2k/24k), `commit_messages` (4k/16k), and JSON `files_modified` (edits/writes incl. new files + linked commits' adds/changes; deletions omitted).
- Dead code dropped: `commit_links._shas`, `edit_hunks.parse_unified`, `investigate.LEAD_KINDS`, `repo_files.FILE_GRAIN`.

## [0.5.34] - unreleased

- `investigate` ranking now sorts the evidence tier before the match tier in `rank_key`: a fresh curated note outranks any raw lead and a stale one never hides raw evidence, even when the raw lead carries the stronger match basis (a goal-only fresh scar previously lost to `resolved`/path-backed raw leads). This makes the code match the documented tier order (fresh < direct raw < bare claims). Failing-first test `test_fresh_curated_scar_outranks_resolved_raw_lead`.

## [0.5.33] - unreleased

- Curator defaults switch to `meta/muse-spark-1.3-contributor` at thinking `high` (`commandcode/deepseek/deepseek-v4.1-flash` at `low` hit usage limits): `settings.json` `journal` block, `scripts/curate.mjs` `parseArgs`, and `curate_trigger.DEFAULTS` stay in sync, with docs updated.

## [0.5.31] - unreleased

The 3-layer journal arc (`raw` / `notes` / `assets`) in one release summary; each slice keeps its own entry below.

- 0.5.28 — stateless `journal` provider: the `notes` and `assets` SQL tables (`retention='transient'`, `keys=('cite',)`), `_journal` isolation from normal recording discovery, append-only `supersedes` lifecycle (cycles, forks, tombstones, cross-repo rejection), code-bound freshness, and unclipped `show <asset_cite>`.
- 0.5.29 — three-layer retrieval: `investigate --layer raw|notes|assets` (the one new flag, operator-approved), notes ranked into the unchanged four views with `covered_by_note` dedup, header-only asset rows after the first round, and curated notes first in the `inspect --intent change` pre-flight.
- 0.5.30 — gated read-through curation: the `settings.json` `journal` block (`enabled: false`), `stale_hit` and `uncurated_signal_cluster` gates, the atomic per-`(target, HEAD)` cooldown lock, the `<= 32 KiB` packet, and a stdlib detached spawn with `REMEMBER_NO_CURATE=1`.
- 0.5.31 — `scripts/curate.mjs`, the Pi SDK v1.7.0 runner: bare `ResourceLoader`, `noTools: "all"`, inline `journal_note`/`journal_asset` tools whose gates throw (so Pi records `isError: true`), one prompt bounded by a wall clock and call/error caps; plus `SKILL.md`/`README.md` journal documentation and decisions D156–D170. `ModelRuntime.create` receives `authPath`/`modelsPath` (it takes no `agentDir`), and note synthesis fields are length-bounded.

## [0.5.30] - unreleased

- Read-through curation is opt-in: `settings.json` gains a `journal` block (`enabled: false`, `model`, `thinking`, `command`, `cooldown_seconds`, `timeout_seconds`) with `REMEMBER_CURATE`, `REMEMBER_CURATOR_MODEL`, `REMEMBER_CURATOR_THINKING`, `REMEMBER_CURATOR_CMD` and `REMEMBER_CURATOR_TIMEOUT` overrides. Defaults stay `commandcode/deepseek/deepseek-v4.1-flash` at thinking `low`.
- `curate_trigger` decides in memory whether a curator run is warranted: the `stale_hit` gate (an active note is `drifted`/`stale`) and the `uncurated_signal_cluster` gate (two or more pitfall/decision leads no active note cites). Only `investigate` and `inspect` evaluate them, and `REMEMBER_NO_CURATE=1` (set in every child, and by the test harness by default) blocks recursion.
- An atomic per-`(target, HEAD)` cooldown lock, the `<= 32 KiB` evidence packet and `curate.log` live under the cache store path — never in the analyzed repository. The spawn is a stdlib `Popen` detached from the foreground (`start_new_session`), with curator sessions defaulting to `<pi root>/_journal/--<cwd slug>--`; a missing Node or failing curator never changes the answer.
- `tests/support.py:invoke` defaults `REMEMBER_NO_CURATE=1`, so no test can spawn a background model unless it asks for one.

## [0.5.29] - unreleased

- `investigate --layer raw|notes|assets` (comma-separated or repeatable; default all three) selects memory layers. This is the single new CLI flag, allowed by operator amendment to the standing "no new CLI flags" constraint (D165); the 10-operation set and the envelope are unchanged.
- Layer 2 notes join the four evidence views as `evidence: "curated_note"` leads (`scar`/`quirk` → pitfall, `invariant` → invariant, `decision` → decision); layer 3 assets are header-only `section: "asset"` rows (name, trigger, summary, freshness) placed right after the first view round — `body` is read only through `show <cite>`.
- Ranking puts fresh curated memory first (tier 0), drifted notes next (1), direct raw records (2), stale/unverified notes (3) and bare assistant claims last (4); a fresh note that cites a raw lead's ref suppresses that duplicate (`suppressed.covered_by_note`).
- `--layer notes,assets` skips Git commits/changes and the recording scan entirely (`prior_work` empty, `views.task.state: "not_searched"`); `--layer raw` never loads the journal provider.
- `inspect --intent change` lists curated notes and assets bound to the targets first in its `preflight` brief; `--format table` shows asset name/trigger and marks `[drifted]`/`[stale]`/`[unverified]` notes.
- `investigate` reports `scope.layers` and `scope.providers` so a layer-limited run is visible in the envelope.

## [0.5.28] - unreleased

- New stateless `journal` provider (Layer 2 `notes` and Layer 3 `assets` SQL tables, `retention='transient'`, `keys=('cite',)`): every row is rebuilt per invocation from Pi session JSONL `toolResult` records a curator accepted (`isError` false with a matching `details.schema`). Nothing is persisted and nothing is written into the analyzed repository.
- `journal` has no provider dependencies: `SELECT ... FROM notes` loads neither graph nor recordings. `--recordings` scans the named archive directly (including `_journal` subdirectories); with no archive named, each configured Pi root's `_journal` tree is read.
- Curator sessions under `_journal/` are invisible to normal recording discovery, so they never crowd `--max-recordings` or appear as `events`, yet `show <cite>` still resolves them.
- Lifecycle is append-only: `supersedes` chains, multi-node cycles (`cycles_broken`), concurrent forks (`forks_resolved`), `invalidate`/`deprecate` tombstones and dangling targets (`unresolved_supersedes`) resolve over `(created_at, cite)`; rows from another repository are rejected by the shared Git common-directory `repo_id`.
- Freshness is code-bound: recorded digests are compared against the live tree (`current`, `drifted`, `stale`, `unverified`), and a `micro_skill` entrypoint reports `missing`/`modified`. An absent `_journal` reports `complete: True` with zero rows.
- `show <cite>` on a curated `journal_note`/`journal_asset` result expands its paired tool call unclipped, so a full 8 KiB asset `body` is disclosed only on demand.

## [0.5.27] - unreleased

- Python imports resolve through roots the project declares, read statically (`python_roots`): pytest `pythonpath` (`pyproject.toml`, `pytest.ini`, `setup.cfg`), setuptools `package-dir`/`packages.find.where`, and literal `sys.path.insert/append` in test files (scoped to that file's folder). Rule `python_declared_root`, tried only after the conventional roots. Bootstrapped test suites (e.g. `tests/support.py` adding `scripts/`) now get TESTS edges.
- `vision_drift_tests` joins revisions (and rejected proposals) to tests three ways: a test that imports the revised file (`tests_revised_file`), a revision naming a test (`revision_names_test`), or a test edited in the superseded episode together with the revised code file (`edited_with_revised_file`). Bare file names count when unique in the repo; one row per test and superseded episode with a `revisions` count and `revised_paths`.
- An empty `vision_drift_tests` carries `scope.assessment` (`empty_reason`: `no_revisions_recorded`, `no_revision_paths_in_repo`, `no_test_links_or_test_edits`, `no_test_touches_revised_files`, plus input counts).
- `possible_revision` links keep only path-like tokens outside agent state dirs (`.agents/`, `.claude/`, …); harness-injected user messages (`<task-notification>`, `<command-name>`, empty prose) no longer count as replies to a proposal.
- `untested_hotspots` reports `fan_in`/`test_edges` as `unknown` for languages whose parser was unavailable and lists them after known rows; `orphan_tests` reports `tested_targets` as `unknown` for unparsed test files and lists them only when churn flags them.

## [0.5.26] - unreleased

Stress-test fixes for the 0.5.25 pre-flight and hygiene additions (plan 03).

- `inspect --format table` shows pre-flight, lead and risk rows: excerpt/summary in `text`, only filled columns, test path on verification rows.
- `inspect` page one: target list, source, pre-flight, risk profile and cross-domain siblings, then leads; consumer/dependency/test rows follow.
- `historical_scar`: invariants first, then findings/corrections; other leads must name a target; harness environment failures dropped.
- `regression_history` and `bugfix_without_test` need a path-like token in the link's `matched` (no error families or versions).
- `cross_cutting_sibling`: domain is relative to the target; only incoming IMPORTS/CALLS_STATIC and REFERENCES from another domain.
- `--changed` reads `git status`: tracked edits, then deletions, then untracked; only deletions gives `no_resolvable_paths` with manifest contracts instead of an empty ok. Multi-target runs list `target` rows and preview extra sources.
- Manifest parser keeps `- path:` list items in their block (workflow `cross_cutting_layers` and `historical_scars` match again); retired/deprecated entries raise no missing-path gaps; workflow contracts show a scar before the owner.
- `test_edited_after_failure` and `bugfix_without_test` count only captured code files as production (docs, data, artifacts, paths outside the repo do not suppress).
- Presets: `untested_hotspots` and `orphan_tests` keep code files (no docs/locks/fixtures/goldens/support); `test_weakening_sessions` follows the signal rule (failure earlier in the request, no production edit) and gives one row per edit.
- `is_test` covers Rust `tests.rs`/`*_test.rs` and `.test`/`.spec` for mjs/cjs/jsx/tsx.

## [0.5.25] - unreleased

- `query --preset` runs built-in multi-session hygiene audits: `untested_hotspots`, `orphan_tests`, `vision_drift_tests` and `test_weakening_sessions`.
- `inspect` accepts repeatable `--path` and `--changed`, and emits a `preflight` brief: manifest contracts (`.harness/invariants.yaml`, `architecture/workflows/*.yaml`, `flags.json`), historical scars, `possible_regression` links and commit requests from linked sessions.
- `impact` reports `cross_cutting_sibling` rows for REFERENCES/CALLS_STATIC/IMPORTS across domains and a `cross_cutting_siblings` risk-profile count.
- New `signals` kinds: `test_edited_after_failure` (strong `test_weakened_after_failure` subtype when removals exceed additions) and `bugfix_without_test` for regression-linked commits that skip tests.
- `manifest_refs` reads path references from YAML invariant/workflow manifests and `flags.json`, including glob entries.
- `SKILL.md`: pre-flight/hygiene triggers, preset usage and the new signal kinds.

## [0.5.24] - unreleased

- Active-session exclusion now also covers Pi, which exports no session id: a recording with a recent mtime whose tail is an assistant message with an in-flight `toolCall` is dropped from every scan. `--include-current` opts back in.
- `investigate` surfaces assistant-discovered findings (root causes, quirks, workarounds, hard constraints) as `pitfall` leads with kind `assistant_finding`, ranked above raw tool failures.
- Noise suppression for transient edit mismatches, reads of missing files and probe commands (`ls`/`rg`/`git status`/…) that exit non-zero without a real error; failed-operation excerpts start at the first genuine error line.
- `trace` gains `conclusion` rows (latest assistant finding plus the final message) and a `reason` field for failed operations; table output uses trace-specific columns and wider limits for text, command and reason.
- `inspect` reads gitignored, unindexed repository files (e.g. `.agents/` artifacts) instead of reporting unresolved, and `activity` keeps rows whose paths are outside the repository.
- `SKILL.md`: when-to-use/skip guidance, `--format table` on every operation, and dedented rules section.

## [0.5.23] - unreleased

- Google Antigravity support: `antigravity` profile (v1) for `transcript_full.jsonl` under `~/.gemini/antigravity-cli/brain` and `~/.gemini/antigravity/brain`, added to `settings.json` and the default recording roots.
- Linear `step-N` ancestry; tool results pair positionally with the preceding `PLANNER_RESPONSE.tool_calls`; dispatch `exit_code` is read from `Command exited with code N` and status decides the outcome.
- `read_file`/`edit_file`/`write_file` adapters: `Showing lines a-b of n` ranges, `Target`/`Replacement` hunks, `Content` writes and `Append` edits; exit-code and range markers never leak into payload text.
- Compact `transcript.jsonl` and `chunks/` duplicates are skipped during discovery and citation lookup; workspace roots, multi-root and parent-session links come read-only from sibling `conversation_summaries.db` (WAL-aware static open), with `history.jsonl` as fallback.
- `ANTIGRAVITY_CONVERSATION_ID` excludes the current session; `<user_request>` is prose while `additional_metadata`, `user_settings_change` and `system_message` are harness context.

## [0.5.22] - unreleased

- Merge `origin/main`: lint job with `ruff.toml`, CI matrix, Dependabot, architecture overview and workflow tables from the shared foundation.
- `references/history.md` keeps the compact lane wording over the restored upstream copy; `.agents` artifacts and state directories stay untracked.

## [0.5.21] - unreleased

- DeepSeek Harness (dsh) support: `dsh` profile, `~/.dsh/sessions` recording root, `.jsonl.zstd` decoding (stdlib `compression.zstd`, `zstandard`, or the `zstd` CLI) and zstd-aware citation lookup.
- Workflow and recon tables load only when the legacy `_engine` package is installed; without it they are empty and `workflow` coverage reports `unavailable`.
- Lint: `ruff.toml` (py311, line 120, E4/E7/E9/F) and a CI lint job; the suite is clean under it.
- CI matrix now covers Python 3.11 and 3.14 on Ubuntu, macOS and Windows.
- Weekly Dependabot updates for pip.
- `.python-version` pins 3.14 for local development.
- Architecture overview in `references/architecture.md`.
- Parser tests skip when the optional tree-sitter extras are absent instead of failing.
