"""Recoverable catalogue replacement for the single-worker MongoDB deployment."""
import logging
import uuid

from pymongo.errors import PyMongoError


logger = logging.getLogger(__name__)
PENDING_IMPORT_ID = "catalogue_import_pending"
BACKUP_QUERY = {"$or": [{"kind": "catalogue_import_backup"}, {"_id": "links_import_backup"}]}


async def recover_pending_import(db):
    """Finish a committed collection swap, or cancel an unswapped preparation.

    The stage exists before rename and is consumed by rename. Keep it until the
    journal is cleared so a restart can determine the outcome of an interrupted
    rename, including a lost acknowledgement. Call under the catalogue lock.
    """
    pending = await db.metadata.find_one({"_id": PENDING_IMPORT_ID})
    if pending is None:
        return

    stage_exists = pending["stage_name"] in await db.list_collection_names()
    if not stage_exists:
        settings = pending["settings"]
        await db.settings.replace_one({"id": settings["id"]}, settings, upsert=True)

    await db.metadata.update_one(
        {"_id": pending["backup_id"]},
        {"$set": {"import_status": "cancelled" if stage_exists else "completed"}},
    )
    await db.metadata.delete_one({"_id": PENDING_IMPORT_ID, "backup_id": pending["backup_id"]})
    if stage_exists:
        await db.drop_collection(pending["stage_name"])


async def replace_catalogue(db, documents, previous_settings, imported_settings, timestamp):
    """Keep an immutable pre-import copy and record enough state for recovery."""
    import_id = uuid.uuid4().hex
    stage_name = "links_import_stage_" + import_id
    backup_id = "links_import_backup_" + import_id
    stage = db[stage_name]
    journal_attempted = False
    try:
        await stage.create_index("id", unique=True)
        await stage.create_index("custom_order")
        if documents:
            await stage.insert_many([dict(document) for document in documents])

        # A fresh namespace for every backup also protects it from retries.
        await db.links.aggregate([{"$out": backup_id}]).to_list(length=None)
        await db.metadata.insert_one({
            "_id": backup_id,
            "kind": "catalogue_import_backup",
            "collection": backup_id,
            "settings": previous_settings,
            "created_at": timestamp,
            "count": await db[backup_id].count_documents({}),
            "import_status": "prepared",
        })

        # Set the flag before writing because the acknowledgement may be lost.
        journal_attempted = True
        await db.metadata.insert_one({
            "_id": PENDING_IMPORT_ID,
            "backup_id": backup_id,
            "stage_name": stage_name,
            "settings": imported_settings,
        })
        try:
            await stage.rename("links", dropTarget=True)
        except PyMongoError:
            await recover_pending_import(db)
            backup = await db.metadata.find_one({"_id": backup_id})
            if backup["import_status"] != "completed":
                raise
        else:
            await recover_pending_import(db)
        return backup_id
    finally:
        # Once the journal might exist, recovery owns cleanup. Dropping the
        # stage here would make a failed rename look like a successful commit.
        if not journal_attempted:
            try:
                await db.drop_collection(stage_name)
            except PyMongoError:
                logger.exception("Could not remove uncommitted import stage %s", stage_name)
