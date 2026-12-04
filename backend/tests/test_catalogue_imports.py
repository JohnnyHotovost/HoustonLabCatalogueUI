"""Integration tests against a temporary database on TEST_MONGO_URL.

The connection must permit creating/removing databases with the
catalogue_import_test_ prefix. MongoDB Database Tools are required for restore.
"""
import asyncio
import copy
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import requests
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo import MongoClient
from pymongo.errors import AutoReconnect

from catalogue_imports import PENDING_IMPORT_ID, replace_catalogue


BACKEND = Path(__file__).resolve().parents[1]
TIMESTAMP = "2026-01-02T03:04:05+00:00"
SETTINGS = {"id": "test-settings", "sort_mode": "custom", "open_in_new_tab": True, "show_inactive_public": False}


def links(count, prefix="link"):
    return [
        {
            "id": f"{prefix}-{i}", "title": f"Catalogue {i}",
            "url": f"https://example.org/catalogue/{i}",
            "logo_url": f"https://example.org/logo/{i}.png",
            "logo_data": None, "clicks": i * 7, "is_active": i % 3 != 1,
            "is_favorite": i % 2 == 0, "custom_order": i * 3,
            "created_at": TIMESTAMP, "updated_at": TIMESTAMP,
        }
        for i in range(count)
    ]


def stop_process(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@pytest.fixture
def database():
    uri = os.environ.get("TEST_MONGO_URL")
    if not uri:
        pytest.fail("Set TEST_MONGO_URL to a disposable MongoDB test service.")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    name = "catalogue_import_test_" + uuid.uuid4().hex
    db = client[name]
    db.links.insert_many(links(2, "original"))
    db.settings.insert_one(copy.deepcopy(SETTINGS))
    try:
        yield db
    finally:
        client.drop_database(name)
        client.close()


@pytest.fixture
def api(database, tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/api"
    username, password = "test-admin", secrets.token_urlsafe(24)
    env = {
        **os.environ, "MONGO_URL": os.environ["TEST_MONGO_URL"], "DB_NAME": database.name,
        "JWT_SECRET": secrets.token_urlsafe(48), "CORS_ORIGINS": "*",
        "TEMP_ADMIN_USERNAME": username, "TEMP_ADMIN_PASSWORD": password,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    process = None
    log = (tmp_path / "api.log").open("w")
    session = requests.Session()
    session.trust_env = False

    def restart():
        nonlocal process
        stop_process(process)
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=BACKEND, env=env, stdout=log, stderr=log,
        )
        for _ in range(150):
            if process.poll() is not None:
                pytest.fail("Test API exited. See " + str(tmp_path / "api.log"))
            try:
                if session.get(url + "/health", timeout=1).status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.1)
        pytest.fail("Test API did not become ready.")

    def request(method, path, **kwargs):
        return session.request(method, url + path, timeout=15, **kwargs)

    try:
        restart()
        response = request("POST", "/auth/login", json={"username": username, "password": password})
        assert response.status_code == 200
        session.headers["Authorization"] = "Bearer " + response.json()["access_token"]
        yield SimpleNamespace(
            request=request, db=database, restart=restart,
            stop=lambda: stop_process(process), url=url, headers=dict(session.headers),
        )
    finally:
        stop_process(process)
        session.close()
        log.close()


def exported(api):
    response = api.request("GET", "/admin/export")
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("payload", [
    {}, {"settings": SETTINGS}, {"links": None}, {"links": []},
    {"links": [], "confirm_empty": True},
    {"links": [dict(links(1)[0], created_at="invalid-date")]},
    {"links": links(1) * 2},
])
def test_invalid_or_unconfirmed_import_preserves_catalogue(api, payload):
    before = exported(api)
    response = api.request("POST", "/admin/import", json=payload)
    assert response.status_code == 422
    assert exported(api) == before
    assert api.request("GET", "/admin/import/backups").json() == []


def test_preview_is_read_only_and_rejects_stale_content(api):
    before = exported(api)
    payload = {"links": links(3)}
    preview = api.request("POST", "/admin/import/preview", json=payload).json()
    assert preview["current_count"] == 2 and preview["import_count"] == 3
    assert exported(api) == before
    assert api.request("GET", "/admin/import/backups").json() == []
    change = api.request("PUT", "/admin/links/original-0", json={"title": "Changed after preview"})
    assert change.status_code == 200
    after = exported(api)
    response = api.request("POST", "/admin/import", json=payload, params={"expected_revision": preview["revision"]})
    assert response.status_code == 409
    assert exported(api) == after


def test_click_does_not_invalidate_preview(api):
    payload = {"links": links(1)}
    preview = api.request("POST", "/admin/import/preview", json=payload).json()
    assert api.request("POST", "/links/original-0/click").status_code == 200
    response = api.request("POST", "/admin/import", json=payload, params={"expected_revision": preview["revision"]})
    assert response.status_code == 200
    backup = api.request("GET", "/admin/import/backups/" + response.json()["backup_id"]).json()
    assert backup["links"][0]["clicks"] == 1


def test_repeated_imports_keep_downloadable_original_and_legacy_backups(api):
    before = exported(api)
    list(api.db.links.aggregate([{"$out": "links_import_backup"}]))
    api.db.metadata.insert_one({"_id": "links_import_backup", "settings": before["settings"], "created_at": TIMESTAMP})
    payload = {"links": links(1)}
    first = api.request("POST", "/admin/import", json=payload)
    second = api.request("POST", "/admin/import", json=payload)
    assert first.status_code == second.status_code == 200
    one, two = first.json()["backup_id"], second.json()["backup_id"]
    assert one != two
    assert api.request("GET", "/admin/import/backups/" + one).json() == before
    assert api.request("GET", "/admin/import/backups/links_import_backup").json() == before
    assert len(api.request("GET", "/admin/import/backups/" + two).json()["links"]) == 1
    assert len(api.request("GET", "/admin/import/backups").json()) == 3
    restored = api.request("POST", "/admin/import", json=before)
    assert restored.status_code == 200 and exported(api) == before


def test_empty_catalogue_requires_confirmation_and_survives_restart(api):
    before = exported(api)
    payload = {"links": []}
    preview = api.request("POST", "/admin/import/preview", json=payload)
    assert preview.status_code == 200 and preview.json()["import_count"] == 0
    first = api.request("POST", "/admin/import", json=payload, params={"confirm_empty": "true"})
    second = api.request("POST", "/admin/import", json=payload, params={"confirm_empty": "true"})
    assert first.status_code == second.status_code == 200
    assert api.request("GET", "/admin/import/backups/" + first.json()["backup_id"]).json() == before
    assert api.request("GET", "/admin/import/backups/" + second.json()["backup_id"]).json()["links"] == []
    api.restart()
    assert exported(api)["links"] == []


@pytest.mark.parametrize("count", [1, 500, 501])
def test_roundtrip_preserves_complete_fields_and_rank_gaps(api, count):
    payload = {"links": links(count), "settings": dict(SETTINGS, sort_mode="clicks")}
    # Valid embedded SVG, used only to check exact JSON preservation.
    payload["links"][0]["logo_data"] = "data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciLz4="
    before_admin = list(api.db.admins.find())
    response = api.request("POST", "/admin/import", json=payload)
    assert response.status_code == 200 and response.json()["count"] == count
    first = exported(api)
    assert first == payload
    assert api.request("POST", "/admin/import", json=first).status_code == 200
    assert exported(api) == payload
    assert list(api.db.admins.find()) == before_admin
    reordered = [link["id"] for link in reversed(payload["links"])]
    assert api.request("PUT", "/admin/links/reorder/items", json={"link_ids": reordered}).status_code == 200
    assert [link["id"] for link in exported(api)["links"]] == reordered


def test_concurrent_confirmations_detect_stale_preview(api):
    preview = api.request("POST", "/admin/import/preview", json={"links": links(1)}).json()
    def submit(prefix):
        return requests.post(api.url + "/admin/import", headers=api.headers,
                             json={"links": links(1, prefix)}, params={"expected_revision": preview["revision"]}, timeout=15)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ["first", "second"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert len(exported(api)["links"]) == 1
    assert len(api.request("GET", "/admin/import/backups").json()) == 1


@pytest.mark.parametrize("after_rename", [False, True])
def test_rename_connection_failure_has_known_outcome(database, after_rename):
    async def scenario():
        client = AsyncIOMotorClient(os.environ["TEST_MONGO_URL"])
        db = client[database.name]
        original_rename = AsyncIOMotorCollection.rename
        async def broken_rename(collection, *args, **kwargs):
            if after_rename:
                await original_rename(collection, *args, **kwargs)
            raise AutoReconnect("Simulated lost connection during rename")
        try:
            with patch.object(AsyncIOMotorCollection, "rename", broken_rename):
                if after_rename:
                    await replace_catalogue(db, links(3), SETTINGS, dict(SETTINGS, sort_mode="latest"), TIMESTAMP)
                else:
                    with pytest.raises(AutoReconnect):
                        await replace_catalogue(db, links(3), SETTINGS, dict(SETTINGS, sort_mode="latest"), TIMESTAMP)
            assert await db.metadata.find_one({"_id": PENDING_IMPORT_ID}) is None
            assert await db.links.count_documents({}) == (3 if after_rename else 2)
            assert (await db.settings.find_one())["sort_mode"] == ("latest" if after_rename else "custom")
            assert not any(n.startswith("links_import_stage_") for n in await db.list_collection_names())
        finally:
            client.close()
    asyncio.run(scenario())


def test_settings_failure_recovers_on_real_api_restart(api):
    async def interrupted_import():
        client = AsyncIOMotorClient(os.environ["TEST_MONGO_URL"])
        db = client[api.db.name]
        original_replace = AsyncIOMotorCollection.replace_one
        async def broken_settings(collection, *args, **kwargs):
            if collection.name == "settings":
                raise AutoReconnect("Simulated interruption after links swap")
            return await original_replace(collection, *args, **kwargs)
        try:
            with patch.object(AsyncIOMotorCollection, "replace_one", broken_settings):
                with pytest.raises(AutoReconnect):
                    await replace_catalogue(db, links(3), SETTINGS, dict(SETTINGS, sort_mode="latest"), TIMESTAMP)
            assert await db.metadata.find_one({"_id": PENDING_IMPORT_ID}) is not None
        finally:
            client.close()
    asyncio.run(interrupted_import())
    api.restart()
    restored = exported(api)
    assert len(restored["links"]) == 3 and restored["settings"]["sort_mode"] == "latest"
    assert api.db.metadata.find_one({"_id": PENDING_IMPORT_ID}) is None


def test_uncommitted_stage_is_cancelled_on_restart(api):
    before = exported(api)
    stage, backup = "links_import_stage_test", "links_import_backup_test"
    api.db[stage].insert_many(links(4))
    list(api.db.links.aggregate([{"$out": backup}]))
    api.db.metadata.insert_one({"_id": backup, "kind": "catalogue_import_backup", "collection": backup,
                               "settings": SETTINGS, "created_at": TIMESTAMP, "count": 2, "import_status": "prepared"})
    api.db.metadata.insert_one({"_id": PENDING_IMPORT_ID, "backup_id": backup, "stage_name": stage,
                               "settings": dict(SETTINGS, sort_mode="latest")})
    api.restart()
    assert exported(api) == before
    assert stage not in api.db.list_collection_names()
    assert api.db.metadata.find_one({"_id": backup})["import_status"] == "cancelled"


def test_full_database_archive_restores_accounts_indexes_and_all_backups(api, tmp_path):
    dump = os.environ.get("MONGODUMP_BINARY") or shutil.which("mongodump")
    restore = os.environ.get("MONGORESTORE_BINARY") or shutil.which("mongorestore")
    assert dump and restore, "Install MongoDB Database Tools or set MONGODUMP_BINARY and MONGORESTORE_BINARY."
    payload = {"links": links(501), "settings": SETTINGS}
    assert api.request("POST", "/admin/import", json=payload).status_code == 200
    assert api.request("POST", "/admin/import", json=payload).status_code == 200
    api.stop()
    def snapshot(db):
        return {
            name: (sorted(db[name].find(), key=lambda row: str(row["_id"])), db[name].index_information())
            for name in db.list_collection_names()
        }
    before = snapshot(api.db)
    archive = tmp_path / "backup.archive.gz"
    target = api.db.name + "_restored"
    with (tmp_path / "restore.log").open("w") as log:
        try:
            subprocess.run([dump, "--uri", os.environ["TEST_MONGO_URL"], "--db", api.db.name, "--gzip",
                            f"--archive={archive}"], check=True, stdout=log, stderr=log, timeout=30)
            subprocess.run([restore, "--uri", os.environ["TEST_MONGO_URL"], "--gzip", f"--archive={archive}",
                            "--nsFrom", api.db.name + ".*", "--nsTo", target + ".*"],
                           check=True, stdout=log, stderr=log, timeout=30)
            assert snapshot(api.db.client[target]) == before
        finally:
            api.db.client.drop_database(target)
