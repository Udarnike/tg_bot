#!/bin/bash
set -e

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$PGDATA"
    chown -R postgres:postgres "$PGDATA"
    exec gosu postgres "$0" "$@"
fi

if [ ! -f "$PGDATA/standby.signal" ]; then
    echo "Replica data directory is empty. Starting base backup from master..."
    rm -rf "${PGDATA:?}"/*

    until pg_isready -h "$MASTER_HOST" -p "$MASTER_PORT" -U "$POSTGRES_USER"; do
        echo "Waiting for master PostgreSQL..."
        sleep 2
    done

    export PGPASSWORD="$REPL_PASSWORD"
    pg_basebackup -h "$MASTER_HOST" -p "$MASTER_PORT" -U "$REPL_USER" -D "$PGDATA" -Fp -Xs -P -R
    echo "Replica base backup completed."
fi

exec docker-entrypoint.sh "$@"
