"""Pure catalogue data preparation helpers (no database connection)."""
import uuid
from datetime import datetime, timezone


def ordered_link_ids(requested, current):
    if len(set(requested)) != len(requested):
        raise ValueError("Pořadí obsahuje duplicitní odkazy")
    current_ids = {item["id"] for item in current}
    if not set(requested).issubset(current_ids):
        raise ValueError("Pořadí obsahuje neexistující odkazy")
    remaining = sorted(current, key=lambda item: (item["custom_order"], item["title"].lower(), item["id"]))
    selected = set(requested)
    return list(requested) + [item["id"] for item in remaining if item["id"] not in selected]


def normalize_timestamp(value, fallback):
    if not value:
        return fallback
    date = datetime.fromisoformat(value)
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone.utc).isoformat()


def prepare_import_documents(links, timestamp):
    seen = set()
    ordered = []
    for index, link in enumerate(links):
        item = dict(link)
        item["id"] = item.get("id") or str(uuid.uuid4())
        if item["id"] in seen:
            raise ValueError("Import obsahuje duplicitní ID")
        seen.add(item["id"])
        item["created_at"] = normalize_timestamp(item.get("created_at"), timestamp)
        item["updated_at"] = normalize_timestamp(item.get("updated_at"), timestamp)
        rank = item.get("custom_order")
        ordered.append((index if rank is None else rank, index, item))
    ordered.sort(key=lambda entry: (entry[0], entry[1]))
    result = []
    for index, (_, _, item) in enumerate(ordered):
        item["custom_order"] = index
        result.append(item)
    return result
