#!/usr/bin/env bash
# SifoDrive — PostgreSQL Restore Script
# Usage: ./scripts/restore_postgres.sh <path/to/dump_file>
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <path/to/backup.dump>"
  exit 1
fi

DUMP_FILE="$1"
DB_NAME="${DB_NAME:-sifodrive}"
DB_USER="${DB_USER:-sifodrive}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-5432}"

if [ ! -f "$DUMP_FILE" ]; then
  echo "[restore] Error: file not found: $DUMP_FILE"
  exit 1
fi

echo "[restore] Restoring ${DUMP_FILE} into ${DB_NAME}@${DB_HOST}:${DB_PORT}..."
pg_restore --clean --if-exists --no-owner -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$DUMP_FILE"
echo "[restore] Completed successfully."
