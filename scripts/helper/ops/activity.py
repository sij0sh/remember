"""Per-target activity rows over loaded provider tables (inspect/activity views)."""


def target_rows(providers, path, selected, qualname=None):
    """(observation rows, change rows) for one target, tagged by section; symbols keep selected operations."""
    operations = {row.get("operation_id") for row in selected}
    def keep(row):
        return row.get("path") == path and (not qualname or row.get("operation_id") in operations)
    observed = [{"section": "file_observation", **row} for row in providers.tables.get("file_observations", [])
                if keep(row)]
    changed = [{"section": "change", **row} for row in providers.tables.get("change_observations", [])
               if keep(row)]
    return observed, changed
