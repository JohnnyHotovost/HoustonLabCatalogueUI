import asyncio
import logging
import os
import re
import uuid
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from motor.motor_asyncio import AsyncIOMotorClient
from passlib.context import CryptContext
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument, UpdateOne
from pymongo.errors import PyMongoError
from catalogue_imports import BACKUP_QUERY, recover_pending_import, replace_catalogue
from database_helpers import catalogue_revision, ordered_link_ids, prepare_import_documents
from starlette.middleware.cors import CORSMiddleware
from security_helpers import (LogoFetchError, fetch_public_url, safe_frontend_file)


ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")
frontend_build_dir = ROOT_DIR.parent / "frontend" / "build"
frontend_static_dir = frontend_build_dir / "static"

mongo_url = os.environ["MONGO_URL"]
database_name = os.environ["DB_NAME"]
jwt_secret = os.environ["JWT_SECRET"]
if len(jwt_secret) < 32 or jwt_secret == "change-this-long-random-secret":
    raise RuntimeError("JWT_SECRET must be a unique secret of at least 32 characters")
temp_admin_username = os.environ["TEMP_ADMIN_USERNAME"]
temp_admin_password = os.environ["TEMP_ADMIN_PASSWORD"]

client = AsyncIOMotorClient(mongo_url)
db = client[database_name]
MAX_LINKS = 500
# The deployment uses a single Uvicorn worker. Serialize catalogue mutations
# and snapshots so reads cannot observe half of a recovered import.
catalogue_write_lock = asyncio.Lock()


async def serialize_catalogue_writes():
    async with catalogue_write_lock:
        try:
            await recover_pending_import(db)
        except PyMongoError as exc:
            raise HTTPException(status_code=503, detail="Probíhá obnova přerušeného importu. Zkus to znovu za chvíli.") from exc
        yield

app = FastAPI(title="Catalogue Portal API")
api_router = APIRouter(prefix="/api")
security = HTTPBearer(auto_error=False)
password_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
request_headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_http_url(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("URL je povinná")
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if len(cleaned) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise ValueError("Neplatná URL")
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("URL musí začínat http:// nebo https://")
    # Accessing port also rejects malformed port numbers.
    _ = parsed.port
    return cleaned


def parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_context.verify(password, password_hash)


def create_access_token(username: str, auth_version: str) -> str:
    payload = {
        "sub": username,
        "ver": auth_version,
        "exp": datetime.now(timezone.utc) + timedelta(hours=12),
    }
    return jwt.encode(payload, jwt_secret, algorithm="HS256")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=4, max_length=128)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str


class AdminPasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=4, max_length=128)
    new_username: str = Field(min_length=3, max_length=64)
    new_password: str = Field(min_length=8, max_length=128)


def validate_title(value: str) -> str:
    if not value.strip():
        raise ValueError("Název je povinný")
    return value.strip()


class LinkPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=80)
    url: str
    logo_url: Optional[str] = None
    logo_data: Optional[str] = Field(default=None, max_length=2_800_000)
    is_active: bool = True
    is_favorite: bool = False

    @field_validator("title")
    @classmethod
    def validate_nonblank_title(cls, value: str) -> str:
        return validate_title(value)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return normalize_http_url(value)

    @field_validator("logo_url")
    @classmethod
    def validate_logo_url(cls, value: Optional[str]) -> Optional[str]:
        if value in (None, ""):
            return None
        return normalize_http_url(value)


class LinkUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, min_length=1, max_length=80)
    url: Optional[str] = None
    logo_url: Optional[str] = None
    logo_data: Optional[str] = Field(default=None, max_length=2_800_000)
    is_active: Optional[bool] = None
    is_favorite: Optional[bool] = None

    @field_validator("title", "url", "is_active", "is_favorite")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("Hodnota nesmí být prázdná")
        return value

    @field_validator("title")
    @classmethod
    def validate_nonblank_title(cls, value: str) -> str:
        return validate_title(value)

    @field_validator("url")
    @classmethod
    def validate_optional_url(cls, value: str) -> str:
        return normalize_http_url(value)

    @field_validator("logo_url")
    @classmethod
    def validate_optional_logo_url(cls, value: Optional[str]) -> Optional[str]:
        if value in (None, ""):
            return None
        return normalize_http_url(value)


class LaunchpadLink(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    url: str
    logo_url: Optional[str] = None
    logo_data: Optional[str] = None
    clicks: int
    is_active: bool
    is_favorite: bool
    custom_order: int
    created_at: str
    updated_at: str


class LaunchpadSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    sort_mode: str
    open_in_new_tab: bool
    show_inactive_public: bool


class LaunchpadResponse(BaseModel):
    links: list[LaunchpadLink]
    settings: LaunchpadSettings


class SettingsUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sort_mode: str
    open_in_new_tab: bool
    show_inactive_public: bool = False

    @field_validator("sort_mode")
    @classmethod
    def validate_sort_mode(cls, value: str) -> str:
        if value not in {"alphabetical", "clicks", "custom", "latest"}:
            raise ValueError("Neplatný způsob řazení")
        return value


class ReorderPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_ids: list[str] = Field(min_length=1)


class ImportLinkPayload(LinkPayload):
    id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    clicks: int = Field(default=0, ge=0, le=2**63 - 1)
    custom_order: Optional[int] = Field(default=None, ge=0, le=2**31 - 1)
    created_at: Optional[str] = Field(default=None, max_length=64)
    updated_at: Optional[str] = Field(default=None, max_length=64)


class ImportPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: Optional[dict] = None
    links: list[ImportLinkPayload]


class LogoDiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return normalize_http_url(value)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


async def get_admin_from_token(
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Přihlášení vypršelo")

    try:
        payload = jwt.decode(credentials.credentials, jwt_secret, algorithms=["HS256"])
    except JWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Neplatný token") from exc

    username = payload.get("sub")
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Neplatný token")

    admin = await db.admins.find_one({"username": username}, {"_id": 0})
    if not admin or payload.get("ver") != admin.get("auth_version", "0"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Přihlášení vypršelo")
    return admin


async def get_settings() -> dict:
    settings_doc = await db.settings.find_one({}, {"_id": 0})
    if settings_doc:
        return settings_doc

    settings_doc = {
        "id": str(uuid.uuid4()),
        "sort_mode": "alphabetical",
        "open_in_new_tab": True,
        "show_inactive_public": False,
    }
    await db.settings.insert_one(settings_doc.copy())
    return settings_doc


def sort_links(links: list[dict], sort_mode: str) -> list[dict]:
    if sort_mode == "clicks":
        ordered = sorted(links, key=lambda item: (-item["clicks"], item["title"].lower()))
    elif sort_mode == "custom":
        return sorted(links, key=lambda item: (item["custom_order"], item["title"].lower()))
    elif sort_mode == "latest":
        ordered = sorted(links, key=lambda item: parse_datetime(item["created_at"]), reverse=True)
    else:
        ordered = sorted(links, key=lambda item: item["title"].lower())

    favorites = [item for item in ordered if item.get("is_favorite")]
    regular = [item for item in ordered if not item.get("is_favorite")]
    return favorites + regular


def clean_link_payload(payload: dict) -> dict:
    cleaned = {**payload}
    if "title" in cleaned and cleaned["title"] is not None:
        cleaned["title"] = cleaned["title"].strip()
    if cleaned.get("logo_url") == "":
        cleaned["logo_url"] = None
    if cleaned.get("logo_data") == "":
        cleaned["logo_data"] = None
    return cleaned


def absolute_logo_url(base_url: str, candidate: Optional[str]) -> Optional[str]:
    if not candidate:
        return None
    return urljoin(base_url, candidate.strip())


def is_likely_image_url(url: str) -> bool:
    lowered = url.lower()
    return any(lowered.endswith(ext) for ext in (".ico", ".png", ".jpg", ".jpeg", ".svg", ".webp"))


def extract_logo_candidates(page_url: str, html: str) -> list[tuple[str, str]]:
    patterns = [
        (r'<link[^>]+rel=["\'][^"\']*(?:icon|apple-touch-icon)[^"\']*["\'][^>]+href=["\']([^"\']+)["\']', "icon"),
        (r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']', "meta-image"),
    ]
    candidates: list[tuple[str, str]] = []

    for pattern, source in patterns:
        matches = re.findall(pattern, html, flags=re.IGNORECASE)
        for match in matches:
            absolute = absolute_logo_url(page_url, match)
            if absolute:
                candidates.append((absolute, source))

    parsed = urlparse(page_url)
    favicon_base = f"{parsed.scheme}://{parsed.netloc}"
    candidates.extend(
        [
            (f"{favicon_base}/favicon.ico", "fallback-favicon"),
            (f"{favicon_base}/apple-touch-icon.png", "fallback-apple-touch-icon"),
        ]
    )

    deduplicated: list[tuple[str, str]] = []
    seen = set()
    for candidate, source in candidates:
        if candidate not in seen:
            seen.add(candidate)
            deduplicated.append((candidate, source))
    return deduplicated


def discover_site_logo(url: str) -> dict:
    page_url, _, body = fetch_public_url(url, max_bytes=100_000)
    html = body.decode("utf-8", errors="replace")

    for candidate_url, source in extract_logo_candidates(page_url, html)[:5]:
        try:
            final_url, content_type, _ = fetch_public_url(candidate_url, max_bytes=0)
            if content_type.lower().startswith("image/"):
                return {"found": True, "logo_url": final_url, "source": source}
        except LogoFetchError:
            continue

    return {"found": False, "logo_url": None, "source": None}


async def seed_links_if_empty() -> None:
    if await db.links.count_documents({}):
        return

    sample_links = [
        ("Katalog 01", "https://example.com/katalog-01"),
        ("Katalog 02", "https://example.com/katalog-02"),
        ("Dodavatelský portál", "https://example.com/dodavatelsky-portal"),
        ("Dokumentace", "https://example.com/dokumentace"),
        ("Ceníky", "https://example.com/ceniky"),
        ("Objednávky", "https://example.com/objednavky"),
        ("Znalostní báze", "https://example.com/znalostni-baze"),
        ("Reference", "https://example.com/reference"),
        ("Fleet portál", "https://example.com/fleet-portal"),
        ("Reporting", "https://example.com/reporting"),
        ("Portál partnerů", "https://example.com/partneri"),
        ("Asset knihovna", "https://example.com/assets"),
        ("Status panel", "https://example.com/status"),
        ("Interní návody", "https://example.com/navody"),
        ("Knowledge Hub", "https://example.com/knowledge-hub"),
    ]

    documents = []
    for index, (title, url) in enumerate(sample_links):
        timestamp = now_iso()
        documents.append(
            {
                "id": str(uuid.uuid4()),
                "title": title,
                "url": url,
                "logo_url": None,
                "logo_data": None,
                "clicks": 0,
                "is_active": True,
                "is_favorite": index < 3,
                "custom_order": index,
                "created_at": timestamp,
                "updated_at": timestamp,
            }
        )

    await db.links.insert_many([document.copy() for document in documents])


async def ensure_database_indexes() -> None:
    # Fail visibly if legacy data contains duplicates; never silently delete it.
    await db.links.create_index("id", unique=True)
    await db.links.create_index("custom_order")
    await db.admins.create_index("id", unique=True)
    await db.admins.create_index("username", unique=True)
    await db.settings.create_index("id", unique=True)


async def ensure_seed_data() -> None:
    initialized = await db.metadata.find_one({"_id": "catalogue_initialized"})
    if not initialized:
        # Existing databases, even those with zero links, are not reseeded.
        existing_installation = (
            await db.admins.count_documents({})
            or await db.settings.count_documents({})
            or await db.links.count_documents({})
        )
        if not existing_installation:
            await seed_links_if_empty()
        await db.metadata.update_one(
            {"_id": "catalogue_initialized"},
            {"$setOnInsert": {"initialized_at": now_iso()}},
            upsert=True,
        )

    await get_settings()
    if not await db.admins.count_documents({}):
        await db.admins.insert_one(
            {
                "id": str(uuid.uuid4()),
                "username": temp_admin_username,
                "password_hash": await asyncio.to_thread(hash_password, temp_admin_password),
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
        )
        logger.info("Temporary admin account created: %s", temp_admin_username)


@api_router.get("/")
async def root():
    return {"message": "Catalogue portal API běží"}


@api_router.get("/health")
async def readiness():
    await db.command("ping")
    return {"status": "ok"}


@api_router.get("/launchpad", response_model=LaunchpadResponse)
async def get_launchpad(_write: None = Depends(serialize_catalogue_writes)):
    settings = await get_settings()
    filters = {} if settings["show_inactive_public"] else {"is_active": True}
    links = await db.links.find(filters, {"_id": 0}).to_list(length=None)
    return {"links": sort_links(links, settings["sort_mode"]), "settings": settings}


@api_router.post("/links/{link_id}/click")
async def track_click(link_id: str, _write: None = Depends(serialize_catalogue_writes)):
    result = await db.links.update_one(
        {"id": link_id},
        {"$inc": {"clicks": 1}, "$set": {"updated_at": now_iso()}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Odkaz nebyl nalezen")
    return {"success": True}


# Per-worker, bounded login attempt limiter. A trusted reverse proxy may
# aggregate clients; use a shared limiter for multi-worker deployments.
login_attempts: OrderedDict[str, list[float]] = OrderedDict()


@api_router.post("/auth/login", response_model=LoginResponse)
async def login(payload: LoginRequest, request: Request):
    key = request.client.host if request.client else "unknown"
    now = time.monotonic()
    attempts = [t for t in login_attempts.get(key, []) if now - t < 60]
    if len(attempts) >= 10:
        raise HTTPException(status_code=429, detail="Příliš mnoho pokusů. Zkus to za minutu.", headers={"Retry-After": "60"})
    login_attempts[key] = attempts + [now]
    login_attempts.move_to_end(key)
    if len(login_attempts) > 2048:
        login_attempts.popitem(last=False)

    admin = await db.admins.find_one({"username": payload.username}, {"_id": 0})
    if not admin or not await asyncio.to_thread(verify_password, payload.password, admin["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Neplatné přihlašovací údaje")

    return {"access_token": create_access_token(admin["username"], admin.get("auth_version", "0")), "username": admin["username"]}


@api_router.get("/auth/me")
async def auth_me(admin: dict = Depends(get_admin_from_token)):
    return {"username": admin["username"]}


@api_router.post("/auth/change-credentials")
async def change_credentials(payload: AdminPasswordChangeRequest, admin: dict = Depends(get_admin_from_token)):
    if not await asyncio.to_thread(verify_password, payload.current_password, admin["password_hash"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Aktuální heslo nesouhlasí")

    new_username = payload.new_username.strip()
    if len(new_username) < 3 or len(payload.new_password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Neplatné jméno nebo příliš dlouhé heslo")
    existing = await db.admins.find_one({"username": new_username}, {"_id": 0})
    if existing and existing["id"] != admin["id"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Toto jméno už existuje")

    auth_version = uuid.uuid4().hex
    new_hash = await asyncio.to_thread(hash_password, payload.new_password)
    result = await db.admins.update_one(
        {"id": admin["id"], "password_hash": admin["password_hash"]},
        {"$set": {"username": new_username, "password_hash": new_hash, "auth_version": auth_version, "updated_at": now_iso()}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=409, detail="Přihlašovací údaje již byly změněny")
    return {
        "message": "Přihlašovací údaje byly změněny",
        "username": new_username,
        "access_token": create_access_token(new_username, auth_version),
    }


@api_router.post("/admin/discover-logo")
async def discover_logo(payload: LogoDiscoveryRequest, _: dict = Depends(get_admin_from_token)):
    try:
        return await asyncio.to_thread(discover_site_logo, payload.url)
    except LogoFetchError:
        return {"found": False, "logo_url": None, "source": None}


@api_router.get("/admin/settings", response_model=LaunchpadSettings)
async def get_admin_settings(_: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    return await get_settings()


@api_router.put("/admin/settings", response_model=LaunchpadSettings)
async def update_admin_settings(payload: SettingsUpdatePayload, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    settings = await get_settings()
    updated = {**settings, **payload.model_dump(), "id": settings["id"]}
    await db.settings.update_one({"id": settings["id"]}, {"$set": updated})
    return updated


@api_router.get("/admin/links", response_model=list[LaunchpadLink])
async def get_admin_links(_: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    settings = await get_settings()
    links = await db.links.find({}, {"_id": 0}).to_list(length=None)
    return sort_links(links, settings["sort_mode"])


@api_router.post("/admin/links", response_model=LaunchpadLink)
async def create_link(payload: LinkPayload, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    if await db.links.count_documents({}) >= MAX_LINKS:
        raise HTTPException(status_code=409, detail="Dosažen limit 500 odkazů")
    highest = await db.links.find_one({}, {"custom_order": 1}, sort=[("custom_order", DESCENDING)])
    cleaned = clean_link_payload(payload.model_dump())
    timestamp = now_iso()
    document = {
        "id": str(uuid.uuid4()),
        **cleaned,
        "clicks": 0,
        "custom_order": highest["custom_order"] + 1 if highest else 0,
        "created_at": timestamp,
        "updated_at": timestamp,
    }
    await db.links.insert_one(document.copy())
    return document


@api_router.put("/admin/links/reorder/items")
async def reorder_links(payload: ReorderPayload, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    current = await db.links.find({}, {"_id": 0, "id": 1, "custom_order": 1, "title": 1}).to_list(length=None)
    try:
        ids = ordered_link_ids(payload.link_ids, current)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    timestamp = now_iso()
    if ids:
        await db.links.bulk_write([UpdateOne({"id": link_id}, {"$set": {"custom_order": index, "updated_at": timestamp}}) for index, link_id in enumerate(ids)])
    return {"success": True}


@api_router.put("/admin/links/{link_id}", response_model=LaunchpadLink)
async def update_link(link_id: str, payload: LinkUpdatePayload, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    changes = {**clean_link_payload(payload.model_dump(exclude_unset=True)), "updated_at": now_iso()}
    updated = await db.links.find_one_and_update(
        {"id": link_id}, {"$set": changes}, projection={"_id": 0}, return_document=ReturnDocument.AFTER
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Odkaz nebyl nalezen")
    return updated


@api_router.delete("/admin/links/{link_id}")
async def delete_link(link_id: str, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    result = await db.links.delete_one({"id": link_id})
    if not result.deleted_count:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Odkaz nebyl nalezen")
    return {"success": True}


async def read_catalogue():
    settings = await get_settings()
    links = await db.links.find({}, {"_id": 0}).to_list(length=None)
    return {"settings": settings, "links": sorted(links, key=lambda item: item["custom_order"])}


def prepare_import(payload, settings):
    source = payload.settings if payload.settings is not None else settings
    try:
        imported_settings = SettingsUpdatePayload(
            sort_mode=source.get("sort_mode", settings["sort_mode"]),
            open_in_new_tab=source.get("open_in_new_tab", settings["open_in_new_tab"]),
            show_inactive_public=source.get("show_inactive_public", settings["show_inactive_public"]),
        )
        documents = prepare_import_documents(
            [clean_link_payload(link.model_dump()) for link in payload.links], now_iso()
        )
    except (ValueError, ValidationError) as exc:
        raise HTTPException(status_code=422, detail="Neplatný import: " + str(exc)) from exc

    return documents, {**settings, **imported_settings.model_dump()}


@api_router.get("/admin/export")
async def export_links(_: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    return await read_catalogue()


@api_router.post("/admin/import/preview")
async def preview_import(payload: ImportPayload, _: dict = Depends(get_admin_from_token), _write: None = Depends(serialize_catalogue_writes)):
    current = await read_catalogue()
    documents, settings = prepare_import(payload, current["settings"])
    return {
        "current_count": len(current["links"]),
        "import_count": len(documents),
        "settings_changed": settings != current["settings"],
        "revision": catalogue_revision(current),
    }


@api_router.post("/admin/import")
async def import_links(
    payload: ImportPayload,
    confirm_empty: bool = False,
    expected_revision: Optional[str] = None,
    _: dict = Depends(get_admin_from_token),
    _write: None = Depends(serialize_catalogue_writes),
):
    if not payload.links and not confirm_empty:
        raise HTTPException(status_code=422, detail="Prázdný katalog vyžaduje výslovné potvrzení vyprázdnění.")
    current = await read_catalogue()
    if expected_revision is not None and expected_revision != catalogue_revision(current):
        raise HTTPException(status_code=409, detail="Obsah katalogu se od náhledu změnil. Načti náhled znovu.")
    documents, settings = prepare_import(payload, current["settings"])
    try:
        backup_id = await replace_catalogue(db, documents, current["settings"], settings, now_iso())
    except PyMongoError as exc:
        logger.exception("Catalogue import could not be confirmed")
        raise HTTPException(status_code=503, detail="Import se nepodařilo potvrdit. Před opakováním načti katalog a zálohy importů. Přerušený zápis se při dostupné databázi dokončí nebo zruší automaticky.") from exc
    return {"success": True, "count": len(documents), "backup_id": backup_id}


@api_router.get("/admin/import/backups")
async def list_import_backups(_: dict = Depends(get_admin_from_token)):
    backups = await db.metadata.find(BACKUP_QUERY).sort([("created_at", DESCENDING), ("_id", DESCENDING)]).to_list(length=None)
    result = []
    for backup in backups:
        count = backup.get("count")
        if count is None:
            count = await db[backup["_id"]].count_documents({})
        result.append({"id": backup["_id"], "created_at": backup["created_at"], "count": count})
    return result


@api_router.get("/admin/import/backups/{backup_id}")
async def download_import_backup(backup_id: str, _: dict = Depends(get_admin_from_token)):
    backup = await db.metadata.find_one({"_id": backup_id, **BACKUP_QUERY})
    if backup is None or backup_id not in await db.list_collection_names():
        raise HTTPException(status_code=404, detail="Záloha importu nebyla nalezena.")
    links = await db[backup_id].find({}, {"_id": 0}).sort("custom_order", ASCENDING).to_list(length=None)
    return {"settings": backup["settings"], "links": links}


app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=os.environ["CORS_ORIGINS"].split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup_event():
    await recover_pending_import(db)
    await ensure_database_indexes()
    await ensure_seed_data()


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()


if frontend_static_dir.exists():
    app.mount("/static", StaticFiles(directory=frontend_static_dir), name="frontend-static")


if frontend_build_dir.exists():
    @app.get("/", include_in_schema=False)
    async def serve_frontend_index():
        return FileResponse(frontend_build_dir / "index.html")


    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend_app(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint nebyl nalezen")
        try:
            requested_path = safe_frontend_file(frontend_build_dir, full_path)
        except ValueError:
            raise HTTPException(status_code=404, detail="Soubor nebyl nalezen")
        if requested_path is not None:
            return FileResponse(requested_path)
        return FileResponse(frontend_build_dir / "index.html")
