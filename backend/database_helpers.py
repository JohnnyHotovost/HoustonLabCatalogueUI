"""Pure catalogue data preparation helpers (no database connection)."""
import hashlib
import json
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
    # Full exports retain their ranks, including gaps left by deleted links.
    preserve_ranks = all(link.get("custom_order") is not None for link in links)
    result = []
    for index, (_, _, item) in enumerate(ordered):
        if not preserve_ranks:
            item["custom_order"] = index
        result.append(item)
    return result


def catalogue_revision(catalogue):
    """Invalidate a preview after content changes, allowing ordinary clicks."""
    links = [
        {key: value for key, value in link.items() if key not in {"clicks", "updated_at"}}
        for link in sorted(catalogue["links"], key=lambda link: link["id"])
    ]
    content = json.dumps({"settings": catalogue["settings"], "links": links}, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
