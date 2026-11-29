"""Built-in multi-session test and drift hygiene audit SQL presets."""

# Prose and data files churn without needing tests; hotspots and test lists keep code only.
NON_CODE = "('markdown', 'json', 'jsonl', 'yaml', 'toml', 'text', 'csv', 'xml', 'html', 'css')"
CODE = f"n.language IS NOT NULL AND n.language != '' AND n.language NOT IN {NON_CODE}"
UNPARSED = "FROM gaps WHERE area = 'parser' AND reason = 'parser_unavailable'"
UNPARSED_LANGS = f"unparsed_langs AS (SELECT DISTINCT language {UNPARSED} AND language IS NOT NULL)"
UNPARSED_FILES = f"unparsed_files AS (SELECT DISTINCT path {UNPARSED})"

PRESETS = {
    # Files whose language had no parser have no import/TESTS edges: their counts are "unknown", not 0.
    "untested_hotspots": f"""
WITH churn AS (SELECT path, COUNT(DISTINCT sha) AS n FROM changes GROUP BY path),
inbound AS (
  SELECT target,
         COUNT(DISTINCT CASE WHEN predicate = 'IMPORTS' THEN source END) AS fan_in,
         COUNT(DISTINCT CASE WHEN predicate = 'TESTS' THEN source END) AS test_edges
  FROM edges WHERE predicate IN ('IMPORTS', 'TESTS') GROUP BY target),
{UNPARSED_LANGS}
SELECT n.path,
       n.language,
       COALESCE(c.n, 0) AS commit_churn,
       CASE WHEN u.language IS NOT NULL THEN 'unknown' ELSE COALESCE(i.fan_in, 0) END AS fan_in,
       CASE WHEN u.language IS NOT NULL THEN 'unknown' ELSE COALESCE(i.test_edges, 0) END AS test_edges
FROM nodes n
LEFT JOIN churn c ON c.path = n.path
LEFT JOIN inbound i ON i.target = n.id
LEFT JOIN unparsed_langs u ON u.language = n.language
WHERE n.kind = 'file' AND COALESCE(n.is_test, 0) = 0 AND {CODE}
  AND COALESCE(i.test_edges, 0) = 0 AND (COALESCE(c.n, 0) > 0 OR COALESCE(i.fan_in, 0) > 0)
ORDER BY u.language IS NOT NULL, COALESCE(c.n, 0) + COALESCE(i.fan_in, 0) DESC, COALESCE(i.fan_in, 0) DESC, n.path
""".strip(),
    # An unparsed test file cannot show its targets: listed as "unknown" only when its churn alone flags it.
    "orphan_tests": f"""
WITH churn AS (SELECT path, COUNT(DISTINCT sha) AS n FROM changes GROUP BY path),
targets AS (SELECT source, COUNT(DISTINCT target) AS n FROM edges WHERE predicate = 'TESTS' GROUP BY source),
{UNPARSED_FILES}
SELECT n.path,
       CASE WHEN u.path IS NOT NULL THEN 'unknown' ELSE COALESCE(t.n, 0) END AS tested_targets,
       COALESCE(c.n, 0) AS test_churn
FROM nodes n
LEFT JOIN targets t ON t.source = n.id
LEFT JOIN churn c ON c.path = n.path
LEFT JOIN unparsed_files u ON u.path = n.path
WHERE n.kind = 'file' AND n.is_test = 1 AND {CODE}
  AND n.path NOT GLOB '*fixture*' AND n.path NOT GLOB '*golden*' AND n.path NOT GLOB '*snapshot*'
  AND n.path NOT GLOB '*conftest.py' AND n.path NOT GLOB '*__init__.py'
  AND n.path NOT GLOB '*support.*' AND n.path NOT GLOB '*helpers.*' AND n.path NOT GLOB '*/mod.rs'
  AND ((u.path IS NULL AND COALESCE(t.n, 0) = 0) OR COALESCE(c.n, 0) >= 3)
ORDER BY u.path IS NOT NULL, COALESCE(t.n, 0) ASC, test_churn DESC, n.path
""".strip(),
    # Tests guarding a superseded decision: a revision (or rejected proposal) names a file, and a test
    # imports it, is it, or was edited in the episode whose decision was superseded. Bare file names
    # count when they are unique in the repository.
    "vision_drift_tests": f"""
WITH revisions AS (
  SELECT link_id, relation, response, source, matched FROM episode_links
  WHERE relation = 'possible_revision' OR (relation = 'proposal_response' AND response = 'rejected')),
files AS (SELECT id, path, name, COALESCE(is_test, 0) AS is_test,
                 CASE WHEN {CODE} THEN 1 ELSE 0 END AS is_code FROM nodes n WHERE kind = 'file'),
unique_names AS (SELECT name FROM files GROUP BY name HAVING COUNT(*) = 1),
revised AS (
  SELECT DISTINCT r.link_id, r.source, f.id, f.path, f.is_test, f.is_code FROM revisions r JOIN files f
  ON r.matched LIKE '%"' || f.path || '"%'
     OR (f.name IN (SELECT name FROM unique_names) AND r.matched LIKE '%"' || f.name || '"%')),
hits AS (
  SELECT t.path AS test_path, v.path AS target_path, 'tests_revised_file' AS basis, v.link_id
  FROM revised v JOIN edges e ON e.target = v.id AND e.predicate = 'TESTS' JOIN files t ON t.id = e.source
  WHERE v.is_test = 0
  UNION
  SELECT v.path, v.path, 'revision_names_test', v.link_id FROM revised v WHERE v.is_test = 1
  UNION
  -- The superseded episode edited the revised code file and a test together.
  SELECT t.path, v.path, 'edited_with_revised_file', v.link_id
  FROM revised v
  JOIN episodes ep ON ep.episode_id = v.source
  JOIN operations code ON code.recording_id = ep.recording_id AND code.action = 'file_edit'
       AND code.outcome = 'succeeded' AND code.path = v.path
       AND code."order" BETWEEN ep.start_order AND ep.end_order
  JOIN operations o ON o.recording_id = ep.recording_id AND o.action = 'file_edit' AND o.outcome = 'succeeded'
       AND o."order" BETWEEN ep.start_order AND ep.end_order
  JOIN files t ON t.path = o.path AND t.is_test = 1
  WHERE v.is_test = 0 AND v.is_code = 1)
SELECT h.test_path, h.target_path, h.basis, r.relation, r.response,
       COUNT(DISTINCT h.link_id) AS revisions, MIN(r.matched) AS revised_paths, MIN(h.link_id) AS link_id,
       r.source AS superseded_episode, ep.timestamp
FROM hits h
JOIN revisions r ON r.link_id = h.link_id
LEFT JOIN episodes ep ON ep.episode_id = r.source
GROUP BY h.test_path, h.target_path, h.basis, r.relation, r.response, r.source
ORDER BY ep.timestamp DESC, h.test_path, h.basis
""".strip(),
    # Same rule as the test_edited_after_failure signal: a failed command earlier in the request, and no
    # production code edit in that request (a refactor that also rewrites tests is not weakening).
    "test_weakening_sessions": f"""
WITH weakened AS (
  SELECT eh.recording_id, eh.event_id, eh.session, eh.path,
         SUM(eh.added) AS added, SUM(eh.removed) AS removed, MIN(eh.timestamp) AS timestamp, MIN(eh.ref) AS ref
  FROM edit_hunks eh
  JOIN nodes n ON n.path = eh.path AND n.kind = 'file' AND n.is_test = 1
  GROUP BY eh.recording_id, eh.event_id, eh.path
  HAVING SUM(eh.removed) > SUM(eh.added)),
edits AS (
  SELECT w.*, o."order" AS edit_order, o.request_ref
  FROM weakened w
  JOIN operations o ON o.recording_id = w.recording_id AND o.action = 'file_edit'
       AND (o.call_event_id = w.event_id OR o.result_event_id = w.event_id))
SELECT d.session,
       d.path,
       d.added,
       d.removed,
       d.timestamp,
       COUNT(DISTINCT f.operation_id) AS failed_commands_before_edit,
       d.ref
FROM edits d
JOIN operations f ON f.recording_id = d.recording_id AND f.action = 'command' AND f.outcome = 'failed'
     AND f."order" < d.edit_order AND f.request_ref = d.request_ref
WHERE NOT EXISTS (
  SELECT 1 FROM operations p
  JOIN nodes n ON n.path = p.path AND n.kind = 'file' AND COALESCE(n.is_test, 0) = 0 AND {CODE}
  WHERE p.recording_id = d.recording_id AND p.request_ref = d.request_ref
    AND p.action = 'file_edit' AND p.outcome = 'succeeded')
GROUP BY d.recording_id, d.event_id, d.path
ORDER BY d.removed - d.added DESC, d.timestamp DESC
""".strip(),
}


# Run when a preset returns no rows, to say which input was empty (not "no drift").
DIAGNOSTICS = {
    "vision_drift_tests": """
WITH revisions AS (
  SELECT link_id, matched FROM episode_links
  WHERE relation = 'possible_revision' OR (relation = 'proposal_response' AND response = 'rejected')),
files AS (SELECT path, name FROM nodes WHERE kind = 'file')
SELECT (SELECT COUNT(*) FROM revisions) AS revisions,
       (SELECT COUNT(DISTINCT r.link_id) FROM revisions r JOIN files f
          ON r.matched LIKE '%"' || f.path || '"%' OR r.matched LIKE '%"' || f.name || '"%') AS revisions_naming_repo_files,
       (SELECT COUNT(*) FROM episode_links WHERE relation = 'proposal_response' AND response = 'rejected')
          AS rejected_proposals,
       (SELECT COUNT(*) FROM edges WHERE predicate = 'TESTS') AS test_links
""".strip(),
}


def empty_reason(preset, row):
    """Why a diagnosed preset found nothing, from its DIAGNOSTICS row."""
    if preset == "vision_drift_tests":
        if not row.get("revisions"):
            return "no_revisions_recorded"
        if not row.get("revisions_naming_repo_files"):
            return "no_revision_paths_in_repo"
        if not row.get("test_links"):
            return "no_test_links_or_test_edits"
        return "no_test_touches_revised_files"
    return None
