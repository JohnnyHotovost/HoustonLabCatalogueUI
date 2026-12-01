# Deployment — Linux / Proxmox / Codespaces

## Požadavky
Docker Engine s Compose v2, volný port 8080 (nebo vlastní APP_PORT), dostatek RAM pro Node build a MongoDB. Node.js ani Python na hostiteli nejsou nutné.

## První spuštění

```bash
cp -n .env.example .env
sed -i "s/^JWT_SECRET=$/JWT_SECRET=$(openssl rand -hex 32)/" .env
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 app
```

Frontend se sestaví uvnitř multi-stage Dockerfile. Aplikace je dostupná na http://127.0.0.1:8080. V Codespaces předej port 8080 jako Private. MongoDB není publikována na hostitele.

## Konfigurace

- JWT_SECRET: unikátní náhodný tajný klíč (nesdílet ani necommitovat).
- TEMP_ADMIN_USERNAME / TEMP_ADMIN_PASSWORD: první admin účet, pouze při prázdné kolekci admins. Pro soukromý test je v šabloně admin/admin. V produkci použij silné heslo; existující účet uprav přes administraci.
- APP_BIND_ADDRESS: výchozí 127.0.0.1. Pro přístup z LAN lze po bezpečnostním auditu nastavit 0.0.0.0 a omezit přístup firewallem/reverse proxy s HTTPS.
- APP_PORT: vnější port, výchozí 8080.
- CORS_ORIGINS: výchozí * kvůli kompatibilitě, v produkci omez podle nasazení.

Tato změna řeší deployment, nikoli všechny bezpečnostní nedostatky. Nezveřejňuj testovací instanci.

## Aktualizace a persistence

```bash
git pull
docker compose up -d --build
```

Existující bind mount ./catalogue-data/mongodb:/data/db zůstává beze změny. Nemaž jej při aktualizaci. Změna bootstrap hesla v .env neresetuje existující účet.

## Záloha a obnova

Pro konzistentní zálohu u této samostatné MongoDB pozastav zápisy (např. zastav app), pak vytvoř dump:

```bash
docker compose stop app
docker compose exec -T mongo mongodump --db catalogue_portal --archive --gzip > catalogue-backup.archive.gz
docker compose start app
```

Zálohu ukládej mimo repozitář, chráněnou před přístupem dalších osob. Obnovu testuj nejdříve na oddělené databázi.

## Diagnostika

```bash
docker compose config --quiet
docker compose ps
docker compose logs -f app
```

Pokud v repozitáři není yarn.lock, Yarn zatím generuje lockfile při sestavení. Pro reprodukovatelné buildy jej následně vytvoř a commitni; Dockerfile potom automaticky používá --frozen-lockfile.

## Security hardening (current development branch)

- JWT_SECRET must contain at least 32 characters and must be unique. Rotate any previously published secret. Existing sessions issued before this update require a new login.
- Changing admin credentials invalidates older JWTs, including when the username stays the same.
- Login attempts are limited to 10 requests per minute per client IP, in memory per worker. Reverse proxies may aggregate client addresses; use trusted proxy configuration and a shared limiter before multi-worker/public deployments.
- Automatic logo discovery only fetches public HTTP/HTTPS destinations on standard ports. Redirect destinations are checked and connections use the validated IP. For internal catalogues, set the logo URL manually or upload a logo. Network-level egress controls remain recommended.
- Logo data is limited to 2,800,000 characters per item; import and reorder requests accept up to 500 items.
- Development credentials admin/admin remain deliberately weak. Keep the forwarded port Private. Do not expose this development deployment publicly.
- Run isolated helper tests from the repository root:
  `PYTHONPATH=backend python -m unittest discover -s backend/tests -p test_security_helpers.py`

Full integration tests, external script cleanup, dependency audit and CI remain pending.

## Database reliability (current development branch)

- Existing databases are migrated in place. New unique indexes on links.id, admins.id, admins.username and settings.id reject duplicate legacy data at startup; inspect logs and back up before correcting duplicates.
- Placeholder links seed only on first initialization. An existing installation with an empty catalogue stays empty after restart.
- Catalogue creation and imports accept at most 500 items. Reads and exports no longer silently truncate existing records above that limit.
- Reorder rejects duplicate/unknown IDs, preserves omitted links in their previous relative order and assigns contiguous ranks.
- An import validates its settings, IDs and timestamps, builds an indexed staging collection, and keeps the latest previous links in `links_import_backup`. Previous settings are recorded in the `metadata` document with _id `links_import_backup`. Only then does it rename the staged collection over the live links collection.
- The backup is overwritten by the next successful backup operation and is not a substitute for external mongodump backups. If an import returns an error, inspect the live data and backup before retrying. A network failure during rename can leave the outcome uncertain. The links replacement is atomic at the collection level; settings are written separately. Standalone MongoDB does not support a transaction covering both operations.
- Catalogue writes are serialized in a single backend worker. Do not scale to multiple app replicas without a shared lock or transactional design. Reorder bulk writes are not a multi-document transaction.
- The app healthcheck now verifies MongoDB connectivity via /api/health.

Run pure helper tests from the repository root:
```bash
PYTHONPATH=backend python -m unittest discover -s backend/tests -p 'test_*helpers.py'
```

Integration tests against a disposable MongoDB instance are still required before merging.
