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
(
set -e
umask 077
backup_dir="../catalogue-backups"
mkdir -p "$backup_dir"
backup_file="$backup_dir/catalogue-$(date +%Y%m%d-%H%M%S).archive.gz"
docker compose stop app
trap 'docker compose start app' EXIT
docker compose exec -T mongo mongodump --db catalogue_portal --archive --gzip > "$backup_file.tmp"
test -s "$backup_file.tmp"
mv "$backup_file.tmp" "$backup_file"
docker compose start app
trap - EXIT
)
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
- Logo data is limited to 2,800,000 characters per item; imports restore every validated item from an export, including older catalogues above 500 items.
- Development credentials admin/admin remain deliberately weak. Keep the forwarded port Private. Do not expose this development deployment publicly.
- Run isolated helper tests from the repository root:
  `PYTHONPATH=backend python -m unittest discover -s backend/tests -p test_security_helpers.py`

External script cleanup, dependency updates and CI remain separate follow-up work. Import integration tests are documented below.

## Database reliability (current development branch)

- Existing databases are migrated in place. New unique indexes on links.id, admins.id, admins.username and settings.id reject duplicate legacy data at startup; inspect logs and back up before correcting duplicates.
- Placeholder links seed only on first initialization. An existing installation with an empty catalogue stays empty after restart.
- Manual creation retains the existing limit of 500 items. Import, export and reorder support larger existing catalogues. Complete exports preserve explicit custom_order values, including gaps left by deletions. Partial imports without ranks receive normalized ranks.
- Reorder rejects duplicate/unknown IDs, preserves omitted links in their previous relative order and assigns contiguous ranks.
- Import requires an explicit links array and validates settings, IDs and timestamps before creating a backup or changing data. It stages an indexed replacement and saves a separate collection named links_import_backup_<id>, together with its settings, count and timestamp in metadata. An existing legacy links_import_backup remains available.
- Import backups are retained without automatic deletion. Each additional import creates a new copy. Monitor database disk usage and archive backups externally before manual pruning. Complete database archives must include metadata and every collection. JSON snapshots contain catalogue links and settings, while mongodump also preserves accounts and indexes.
- Catalogue mutations and reads of links/settings are serialized in a single backend worker. Before switching collections, the app records a pending-import journal. If the stage still exists after interruption, recovery cancels that import. If rename consumed the stage, recovery applies the corresponding settings. Startup and the next catalogue request perform recovery before serving data. This requires one worker and exclusive ownership of the staging collections. Before reverting to an older image, let this version resolve any pending import. Reorder bulk writes remain outside a multi-document transaction.
- The app healthcheck now verifies MongoDB connectivity via /api/health.

Run pure helper tests from the repository root:
```bash
PYTHONPATH=backend python -m unittest discover -s backend/tests -p 'test_*helpers.py'
```

## Bezpečný import a obnova katalogu

V administraci vyber soubor přes Import. Server nejprve ověří jeho obsah a zobrazí počet současných i výsledných odkazů. Teprve tlačítko Nahradit katalog provede změnu. Prázdný seznam vyžaduje samostatné zaškrtnutí. Soubor pouze s nastavením je neplatný.

Před potvrzením se ověřuje, zda se obsah nebo nastavení katalogu od náhledu nezměnily. Běžné přičítání kliknutí náhled neruší. Import obnovuje i počty kliknutí obsažené v souboru.

V okně Zálohy importů stáhni požadovaný předchozí stav. Stažený JSON otevři přes Import, zkontroluj náhled a potvrď. Vznikne další záloha stavu před obnovou. Kopie jsou v téže databázi a pro případ ztráty serveru potřebuješ také externí databázový archiv.

API zachovává POST /api/admin/import pro platné neprázdné exporty. POST /api/admin/import/preview je kontrola bez zápisu. Volitelný query parametr expected_revision předá revizi z náhledu. Vyprázdnění vyžaduje query parametr confirm_empty=true, který se nepřebírá z obsahu importovaného souboru. GET /api/admin/import/backups vrací seznam a GET /api/admin/import/backups/{id} stáhne vybraný JSON. Tyto operace vyžadují přihlášení správce.

Po chybě během importu znovu načti katalog a seznam záloh, než akci zopakuješ. Při dostupné databázi aplikace automaticky dokončí nebo zruší rozpracovaný zápis. Zálohy lze číst i během nedokončené obnovy nastavení.

### Ověření úplného archivu

Obnov archiv do prázdné testovací databáze. Pro každou zkoušku použij nové jméno cílové DB. V příkladu nahraď název souboru názvem skutečného archivu vytvořeného výše.

```bash
docker compose exec -T mongo mongorestore --archive --gzip \
  --nsFrom 'catalogue_portal.*' --nsTo 'catalogue_restore_check.*' < ../catalogue-backups/catalogue-YYYYMMDD-HHMMSS.archive.gz
```

Porovnej dokumenty všech kolekcí a definice indexů včetně admins, settings, metadata a všech předimportních kopií. Pro provozní obnovu spusť odpovídající verzi aplikace proti obnovené databázi a ověř přihlášení, veřejné odkazy, loga a export.

### Regresní testy

Vyžadují Python závislosti backendu, pytest, běžící testovací MongoDB a nástroje mongodump/mongorestore. Proměnná TEST_MONGO_URL musí ukazovat na službu určenou pro testování. Testy vytvoří náhodně pojmenované databáze catalogue_import_test_* a po sobě je odstraní. Chybějící služba nebo nástroj způsobí selhání testu.

```bash
PYTHONPATH=backend TEST_MONGO_URL=mongodb://127.0.0.1:27017 \
  python -m pytest -q backend/tests/test_database_helpers.py backend/tests/test_catalogue_imports.py
```

Pokud Database Tools nejsou v PATH, nastav MONGODUMP_BINARY a MONGORESTORE_BINARY na jejich úplné cesty. Sada kontroluje chybné a opakované importy, explicitní vyprázdnění, souběžná potvrzení, zachování celých exportů s 1, 500 a 501 položkami, selhání přepnutí kolekce, skutečný restart po přerušeném zápisu a úplnou obnovu databáze včetně účtů a indexů.
