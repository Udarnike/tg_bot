# devops_bot — Docker branch

1. Copy `.env.example` to `.env`.
2. Insert a real Telegram token in `.env`.
3. Run:

```bash
docker compose -f docker-compose.yaml up --build -d
docker compose -f docker-compose.yaml ps
```

Checks:

```bash
docker exec -it db psql -U postgres -d devops_bot -c "SELECT pg_is_in_recovery();"
docker exec -it db_repl psql -U postgres -d devops_bot -c "SELECT pg_is_in_recovery();"
```

Expected: `db` returns `f`, `db_repl` returns `t`.
