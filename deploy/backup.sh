#!/usr/bin/env bash
# Nightly backup (Phase 8): dump the database, check the dump, encrypt it, copy it to
# Backblaze B2. Run by smpay-backup.timer as the deploy user. Any failure sends an alert.
# Settings: backup.env (see backup.env.example). Keeps the newest 14 copies on the server.
set -euo pipefail
cd "${SMPAY_DIR:-$(dirname "$0")}"
. ./alert.sh
trap 'smpay_alert "Backup FAILED at line $LINENO. See: journalctl -u smpay-backup"' ERR

DC=${DC:-docker compose --env-file .env --env-file release.env}
DB=${DB_SERVICE:-smpay-db}
DIR=${BACKUP_DIR:-backups}
set -a; . "${BACKUP_ENV_FILE:-./backup.env}"; set +a
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE in backup.env}"

umask 077
mkdir -p "$DIR"
plain="$DIR/nightly-$(date -u +%Y%m%dT%H%M%SZ).dump"
trap 'rm -f "$plain"' EXIT   # never leave an unencrypted dump behind
$DC exec -T "$DB" pg_dump -U smpay -Fc smpay > "$plain"
$DC exec -T "$DB" pg_restore --list < "$plain" > /dev/null   # a dump that cannot be read is not a backup
gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 3 \
    --symmetric --cipher-algo AES256 -o "$plain.gpg" "$plain" 3<<<"$BACKUP_PASSPHRASE"
rm -f "$plain"
ls -1t "$DIR"/nightly-*.dump.gpg | tail -n +15 | xargs -r rm --

if [ -n "${B2_BUCKET:-}" ]; then
  export RCLONE_CONFIG_SMPAYB2_TYPE=b2 RCLONE_CONFIG_SMPAYB2_ACCOUNT="$B2_KEY_ID" \
         RCLONE_CONFIG_SMPAYB2_KEY="$B2_APP_KEY"
  rclone copy "$plain.gpg" "smpayb2:$B2_BUCKET/smpay/"
  echo "Backup $(basename "$plain.gpg") copied to B2."
else
  smpay_alert "Backup made but kept on the server only: B2 is not set up in backup.env."
fi
