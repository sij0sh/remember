"""Compact row and table presentation for every operation."""
import json

COLUMNS = ('section', 'kind', 'role', 'dimension', 'action', 'tool', 'outcome', 'relation',
           'path', 'paths', 'line', 'qualname', 'name', 'distance', 'via', 'consumers',
           'test_consumers', 'dependencies', 'callers', 'caller_files', 'lines', 'size',
           'count', 'state', 'command', 'reason', 'files', 'sha', 'boundary_status', 'value',
           'subject', 'text', 'request')


# Defaults and identifiers already carried by `ref`; --verbose keeps them.
QUIET = {"id": None, "key": None, "digest": None, "state": "read", "parse_state": "parsed",
         "is_test": False, "public_candidate": False}


def compact_row(row):
    """A delivered row without identifiers `ref` repeats or values that are the default."""
    out = {}
    for key, value in row.items():
        if key in QUIET and (QUIET[key] is None or value == QUIET[key]):
            continue
        if key == "witness" and isinstance(value, list):
            # The edge ref names both endpoints; keep only what to expand.
            value = [{k: v for k, v in step.items() if k in ("predicate", "edge")
                      or (k == "resolution" and v != "resolved")} for step in value]
        elif isinstance(value, dict) and value.get("kind") in ("file", "symbol") and "ref" in value:
            value = compact_row(value)
        out[key] = value
    return out


def check_fields(fields, rows, known=()):
    """Refuse a --fields name no row carries, instead of printing a blank column; rows=None checks known only."""
    if not fields:
        return
    # Schema order puts the common columns first, where a clipped error message still shows them.
    present = list(dict.fromkeys([*known, *(k for row in rows or () if isinstance(row, dict) for k in row)]))
    unknown = [f for f in fields if f not in present]
    # An empty page cannot show which columns exist, so only a declared schema can refuse it.
    if unknown and (present or rows is None):
        raise ValueError(f"--fields: no column {', '.join(unknown)}; available: {', '.join(present)}")


def project_rows(rows, fields):
    return [{k: row[k] for k in fields if k in row} for row in rows] if fields else list(rows)


def _investigate_display(row):
    """One table view of an investigate row: an asset shows its trigger, a stale note is marked."""
    row = dict(row)
    if row.get('section') == 'asset':
        row['excerpt'] = f"{row.get('trigger_when') or ''}: {row.get('summary') or ''}".strip(': ')
    elif row.get('evidence') == 'curated_note' and row.get('freshness') in ('drifted', 'stale', 'unverified'):
        row['excerpt'] = f"[{row['freshness']}] {row.get('excerpt') or ''}"
    return row


def _inspect_display(row):
    """One table view of an inspect row: excerpt/summary in `text`, a test's path in `path`, no lead ids."""
    row = dict(row)
    if isinstance(row.get('test'), dict) and 'path' not in row:
        row['path'] = row['test'].get('path')
    if row.get('kind') == 'risk_profile':
        row['text'] = (f"consumers {row.get('possible_consumers', 0)} (direct {row.get('direct_consumers', 0)}), "
                       f"cross-domain siblings {row.get('cross_cutting_siblings', 0)}, "
                       f"test candidates {row.get('test_candidates', 0)}")
    elif row.get('excerpt') and not row.get('text'):
        row['text'] = row['excerpt']
    if row.get('section') == 'lead':
        row.pop('id', None)
    return row


def render_table(output, fields=None):
    rows = output['results']
    # First-appearance order: SQL rows keep their SELECT order, aliases and aggregates included.
    present = list(dict.fromkeys(k for row in rows for k in row))
    op = output.get('operation')
    if op == 'query':
        columns = fields or present
    elif op == 'signals':
        wanted = ('section', 'categories', 'excerpt', 'count', 'tools', 'ref')
        columns = fields or [k for k in wanted if k in present] or present
    elif op == 'investigate':
        # Curated assets carry name/trigger; a stale note says so before its excerpt (D164).
        rows = [_investigate_display(row) for row in rows]
        present = list(dict.fromkeys(k for row in rows for k, v in row.items() if v not in (None, '', [], {})))
        wanted = ('section', 'categories', 'excerpt', 'name', 'freshness', 'subject', 'paths', 'match_bases', 'ref')
        columns = fields or [k for k in wanted if k in present]
    elif op == 'inspect':
        # Pre-flight and lead rows carry their meaning in excerpt/categories; source/graph rows in path/text.
        rows = [_inspect_display(row) for row in rows]
        # Only columns some delivered row fills: mixed row kinds would otherwise print mostly blanks.
        present = list(dict.fromkeys(k for row in rows for k, v in row.items() if v not in (None, '', [], {})))
        wanted = ('section', 'kind', 'categories', 'relation', 'reach', 'path', 'line', 'predicate',
                  'direction', 'domain', 'source_manifest', 'id', 'state', 'sha', 'text', 'ref')
        columns = fields or [k for k in wanted if k in present] or present
    elif op == 'trace':
        wanted = ('section', 'dimension', 'action', 'tool', 'outcome', 'relation', 'paths',
                  'command', 'reason', 'sha', 'boundary_status', 'value', 'subject', 'text')
        columns = fields or [k for k in wanted if k in present] or present
    else:
        columns = fields or [k for k in COLUMNS if k in present] or present
    def cell(value, col=None):
        text = json.dumps(value, ensure_ascii=True, separators=(',', ':')) if isinstance(value, (dict, list)) else str(value) if value is not None else ''
        text = text.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
        if op == 'show' and col == 'text':
            return text
        limit = 160 if (op == 'trace' and col in ('text', 'command', 'reason')) else 80
        return text[:limit - 3] + '...' if len(text) > limit else text
    values = [[cell(row.get(k), k) for k in columns] for row in rows]
    widths = [max(len(k), *(len(row[i]) for row in values)) if values else len(k) for i, k in enumerate(columns)]
    delivery = output.get('delivery', {})
    scope = output.get('scope', {})
    lines = [f"{output.get('status', 'ok')} | {output.get('operation', '')} | "
             f"{len(rows)} of {delivery.get('total', '?')} rows | {scope.get('retention', 'transient')}"]
    for key in ('path_result', 'assessment', 'unresolved_mentions'):
        if key in scope:
            lines.append(f'{key}: {json.dumps(scope[key], ensure_ascii=True)}')
    if output.get('views'):
        # Category states survive every page and projection.
        lines.append('views: ' + ' '.join(
            f"{k}={v.get('state')}({v.get('delivered', 0)}/{v.get('eligible', 0)})" for k, v in output['views'].items()))
    primer = output.get('primer')
    if isinstance(primer, str):
        lines.append('primer: ' + primer)
    elif isinstance(primer, list):
        lines.extend(primer)
    if output.get('gaps'):
        lines.append('gaps: ' + json.dumps(output['gaps'], ensure_ascii=True))
    if output.get('results_truncated'):
        lines.append('TRUNCATED: ' + output['results_truncated'])
    if columns:
        lines.append('  '.join(k.ljust(w) for k, w in zip(columns, widths)))
        lines.extend('  '.join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in values)
    if output.get('next'):
        lines.append('next: ' + json.dumps(output['next'], ensure_ascii=True))
    return '\n'.join(lines)
