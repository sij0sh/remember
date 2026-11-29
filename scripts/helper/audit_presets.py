"""Built-in multi-session test and drift hygiene audit SQL presets."""

# Prose and data files churn without needing tests; hotspots and test lists keep code only.
NON_CODE = "('markdown', 'json', 'jsonl', 'yaml', 'toml', 'text', 'csv', 'xml', 'html', 'css')"
CODE = f"n.language IS NOT NULL AND n.language != '' AND n.language NOT IN {NON_CODE}"

PRESETS = {
    "untested_hotspots": f"""
WITH churn AS (SELECT path, COUNT(DISTINCT sha) AS n FROM changes GROUP BY path),
inbound AS (
  SELECT target,
         COUNT(DISTINCT CASE WHEN predicate = 'IMPORTS' THEN source END) AS fan_in,
         COUNT(DISTINCT CASE WHEN predicate = 'TESTS' THEN source END) AS test_edges
  FROM edges WHERE predicate IN ('IMPORTS', 'TESTS') GROUP BY target)
SELECT n.path,
       n.language,
       COALESCE(c.n, 0) AS commit_churn,
       COALESCE(i.fan_in, 0) AS fan_in,
       COALESCE(i.test_edges, 0) AS test_edges
FROM nodes n
LEFT JOIN churn c ON c.path = n.path
LEFT JOIN inbound i ON i.target = n.id
WHERE n.kind = 'file' AND COALESCE(n.is_test, 0) = 0 AND {CODE}
  AND COALESCE(i.test_edges, 0) = 0 AND (COALESCE(c.n, 0) > 0 OR COALESCE(i.fan_in, 0) > 0)
ORDER BY COALESCE(c.n, 0) + COALESCE(i.fan_in, 0) DESC, COALESCE(i.fan_in, 0) DESC, n.path
""".strip(),
    "orphan_tests": f"""
WITH churn AS (SELECT path, COUNT(DISTINCT sha) AS n FROM changes GROUP BY path),
targets AS (SELECT source, COUNT(DISTINCT target) AS n FROM edges WHERE predicate = 'TESTS' GROUP BY source)
SELECT n.path,
       COALESCE(t.n, 0) AS tested_targets,
       COALESCE(c.n, 0) AS test_churn
FROM nodes n
LEFT JOIN targets t ON t.source = n.id
LEFT JOIN churn c ON c.path = n.path
WHERE n.kind = 'file' AND n.is_test = 1 AND {CODE}
  AND n.path NOT GLOB '*fixture*' AND n.path NOT GLOB '*golden*' AND n.path NOT GLOB '*snapshot*'
  AND n.path NOT GLOB '*conftest.py' AND n.path NOT GLOB '*__init__.py'
  AND n.path NOT GLOB '*support.*' AND n.path NOT GLOB '*helpers.*' AND n.path NOT GLOB '*/mod.rs'
  AND (COALESCE(t.n, 0) = 0 OR COALESCE(c.n, 0) >= 3)
ORDER BY tested_targets ASC, test_churn DESC, n.path
""".strip(),
    "vision_drift_tests": """
SELECT s.path AS test_path,
       t.path AS target_path,
       el.relation,
       el.response,
       el.link_id,
       ep.timestamp
FROM edges e
JOIN nodes s ON s.id = e.source AND s.kind = 'file' AND s.is_test = 1
JOIN nodes t ON t.id = e.target
JOIN episode_links el ON (el.relation = 'possible_revision' OR (el.relation = 'proposal_response' AND el.response = 'rejected'))
     AND el.matched LIKE '%"' || t.path || '"%'
LEFT JOIN episodes ep ON ep.episode_id = el.source
WHERE e.predicate = 'TESTS' AND t.path IS NOT NULL
ORDER BY ep.timestamp DESC, s.path, t.path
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
