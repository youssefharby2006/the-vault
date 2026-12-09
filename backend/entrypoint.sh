#!/usr/bin/env bash
set -e

# The database's own initdb.d scripts run only when the volume is created, so a
# deployment that predates auth.sql and conversations.sql would otherwise start
# with no user or conversation tables and 503 on every sign-in. Every file is
# idempotent, so this is a no-op once the schema is current.
echo "Applying database schema..."
python -m src.db.migrate

if [ -d "/app/json_embeddings" ] && [ "$(ls -A /app/json_embeddings/*.json 2>/dev/null)" ]; then
    echo "Synchronizing JSON embeddings with PostgreSQL..."
    # The loader uses ON CONFLICT updates, so rerunning it is safe and also
    # repairs databases that contain only part of the mounted corpus.
    python -m src.db.load_embeddings --dir /app/json_embeddings
else
    echo "No json_embeddings found, skipping data load."
fi

exec uvicorn api:app --host 0.0.0.0 --port 8000 --reload --app-dir src
