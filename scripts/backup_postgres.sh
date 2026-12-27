#!/usr/bin/env bash
# SifoDrive — Automated PostgreSQL Backup Script
# Usage: ./scripts/backup_postgres.sh [backup_dir]
# Retention: keeps 14 daily compressed dumps by default.
set -euo pipefail

BACKUP_DIR="${1:-./backups/postgres}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%d_%H%M%S)"
DB_NAME="${DB_NAME:-sifodrive}"
DB_USER="${DB_USER:-sifodrive}"
DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-5432}"

mkdir -p "$BACKUP_DIR"
OUT_FILE="${BACKUP_DIR}/${DB_NAME}_${TIMESTAMP}.dump"

echo "[backup] Dumping ${DB_NAME} from ${DB_HOST}:${DB_PORT} -> ${OUT_FILE}"
pg_dump -Fc -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" "$DB_NAME" -f "$OUT_FILE"

echo "[backup] Verifying archive integrity..."
pg_restore --list "$OUT_FILE" >/dev/null

echo "[backup] Pruning backups older than ${RETENTION_DAYS} days..."
find "$BACKUP_DIR" -name "${DB_NAME}_*.dump" -type f -mtime +"$RETENTION_DAYS" -delete

echo "[backup] Done: ${OUT_FILE} ($(du -h "$OUT_FILE" | cut -f1))"
