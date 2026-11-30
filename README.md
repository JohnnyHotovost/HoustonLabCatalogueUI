# Katalogový rozcestník

React + FastAPI + MongoDB. Frontend se sestavuje automaticky v Dockeru.

## Rychlý start (Linux / Codespaces)

```bash
cp -n .env.example .env
# Pro nový .env vytvoř unikátní podpisový klíč:
sed -i "s/^JWT_SECRET=$/JWT_SECRET=$(openssl rand -hex 32)/" .env
docker compose up -d --build
docker compose ps
```

Otevři port 8080 (v Codespaces přes panel Ports, viditelnost Private).
Výchozí testovací účet pro novou databázi: admin / admin.
Před sdílením aplikace nastav silné heslo. Existující admin účet se při restartu nemění.

- [Deployment a zálohování](DEPLOYMENT_SERVER.md)
- [Produktový popis](memory/PRD.md)
