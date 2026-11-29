"""Built-in multi-session test and drift hygiene audit SQL presets."""

PRESETS = {
    "untested_hotspots": """
SELECT n.path,
       COUNT(DISTINCT c.sha) AS commit_churn,
       COUNT(DISTINCT CASE WHEN e.predicate = 'IMPORTS' THEN e.source END) AS fan_in,
       COUNT(DISTINCT CASE WHEN e.predicate = 'TESTS' THEN e.source END) AS test_edges
FROM nodes n
LEFT JOIN changes c ON c.path = n.path
LEFT JOIN edges e ON e.target = n.id AND e.predicate IN ('IMPORTS', 'TESTS')
WHERE n.kind = 'file' AND COALESCE(n.is_test, 0) = 0
GROUP BY n.path
HAVING test_edges = 0 AND (commit_churn > 0 OR fan_in > 0)
ORDER BY commit_churn DESC, fan_in DESC, n.path
""".strip(),
    "orphan_tests": """
SELECT n.path,
       COUNT(DISTINCT e.target) AS tested_targets,
       COUNT(DISTINCT c.sha) AS test_churn
FROM nodes n
LEFT JOIN edges e ON e.source = n.id AND e.predicate = 'TESTS'
LEFT JOIN changes c ON c.path = n.path
WHERE n.kind = 'file' AND n.is_test = 1
GROUP BY n.path
HAVING tested_targets = 0 OR test_churn >= 3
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
    "test_weakening_sessions": """
SELECT eh.session,
       eh.path,
       eh.added,
       eh.removed,
       eh.timestamp,
       COUNT(DISTINCT op.operation_id) AS failed_commands_in_session,
       eh.ref
FROM edit_hunks eh
JOIN nodes n ON n.path = eh.path AND n.kind = 'file' AND n.is_test = 1
JOIN operations op ON op.recording_id = eh.recording_id AND op.action = 'command' AND op.outcome = 'failed'
WHERE eh.removed > eh.added
GROUP BY eh.recording_id, eh.event_id, eh.hunk
ORDER BY (eh.removed - eh.added) DESC, eh.timestamp DESC
""".strip(),
}
