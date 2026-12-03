"""Schema-agnostic extraction of harness custom entries (e.g. Pi type='custom') into one transient table.

Core `remember` never interprets opaque custom payloads; SQL queries can inspect `payload` via
`json_extract(payload, ...)` and optional Fact-Plugins can project them into structured tables/leads.
"""
from ..ingest import cite

GRAIN = "one recorded harness custom entry; join sessions USING(recording_id)"
COLUMNS = {
    "recording_id": "TEXT",
    "session": "TEXT",
    "entry_id": "TEXT",
    "parent_id": "TEXT",
    "lane": "TEXT",
    "order": "INTEGER",
    "timestamp": "TEXT",
    "custom_type": "TEXT",
    "payload": "JSON",
    "ref": "JSON",
    "cite": "TEXT",
}


def build(recordings, cache):
    """Extract all recorded custom entries (native_type == 'custom') with full unclipped JSON payloads."""
    rows = []
    seen_refs = set()
    read_errors = 0
    for recording in recordings:
        for event in recording.get("events", ()):
            if event.get("native_type") != "custom" and event.get("purpose") != "custom":
                continue
            ref = event.get("ref")
            if not isinstance(ref, dict):
                continue
            key = (ref.get("file"), ref.get("offset"))
            if key in seen_refs:
                continue
            seen_refs.add(key)
            try:
                record = cache.get(ref)
            except (ValueError, OSError):
                read_errors += 1
                continue
            if not isinstance(record, dict):
                read_errors += 1
                continue
            custom_type = record.get("customType") or record.get("custom_type")
            if not isinstance(custom_type, str) or not custom_type:
                continue
            payload = record.get("data") if "data" in record else record.get("payload")
            row = {
                "recording_id": event.get("recording_id"),
                "session": event.get("session"),
                "entry_id": event.get("external_message_id") or record.get("id"),
                "parent_id": event.get("external_parent_id") or record.get("parentId"),
                "lane": event.get("lane"),
                "order": event.get("order"),
                "timestamp": event.get("timestamp") or record.get("timestamp"),
                "custom_type": custom_type,
                "payload": payload,
                "ref": ref,
            }
            rows.append(cite.tagged(row, ref))
    return rows, {"complete": read_errors == 0, "count": len(rows), "read_errors": read_errors}
