#!/usr/bin/env bash
# Weekly proof that the backups work (Phase 8): take the newest copy from B2 (or from the
# server when B2 is not set up), decrypt it, restore it into a throwaway PostgreSQL container
# with no network, and check the tables. Sends an alert either way. Touches nothing else.
set -euo pipefail
cd "${SMPAY_DIR:-$(dirname "$0")}"
. ./alert.sh
DIR=${BACKUP_DIR:-backups}
set -a; . "${BACKUP_ENV_FILE:-./backup.env}"; set +a
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE in backup.env}"

work=$(mktemp -d)
name="smpay-restore-test-$$"
cleanup() { docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
trap 'smpay_alert "Restore test FAILED at line $LINENO. The backups may not be usable."' ERR

if [ -n "${B2_BUCKET:-}" ]; then
  export RCLONE_CONFIG_SMPAYB2_TYPE=b2 RCLONE_CONFIG_SMPAYB2_ACCOUNT="$B2_KEY_ID" \
         RCLONE_CONFIG_SMPAYB2_KEY="$B2_APP_KEY"
  latest=$(rclone lsf "smpayb2:$B2_BUCKET/smpay/" --include 'nightly-*.dump.gpg' | sort | tail -n1)
  [ -n "$latest" ]
  rclone copyto "smpayb2:$B2_BUCKET/smpay/$latest" "$work/backup.gpg"
  from="B2 copy $latest"
else
  latest=$(ls -1t "$DIR"/nightly-*.dump.gpg | head -n1)
  cp "$latest" "$work/backup.gpg"
  from="server copy $(basename "$latest") (B2 not set up)"
fi
gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 \
    --decrypt -o "$work/backup.dump" "$work/backup.gpg" 3<<<"$BACKUP_PASSPHRASE"

docker run -d --name "$name" --network none --memory 200m --tmpfs /var/lib/postgresql/data \
  -e POSTGRES_USER=smpay -e POSTGRES_PASSWORD=restore-test -e POSTGRES_DB=smpay \
  "${POSTGRES_IMAGE:-postgres:17-alpine}" postgres -c shared_buffers=32MB >/dev/null
q() { docker exec -e PGPASSWORD=restore-test "$name" psql -h 127.0.0.1 -U smpay -d smpay -tAc "$1"; }
# TCP on 127.0.0.1 only answers once initialisation is over (the setup server is socket-only).
for _ in $(seq 90); do q "select 1" >/dev/null 2>&1 && break; sleep 1; done
docker exec -i -e PGPASSWORD=restore-test "$name" \
  pg_restore -h 127.0.0.1 -U smpay -d smpay --no-owner --exit-on-error < "$work/backup.dump"

migrations=$(q "select count(*) from django_migrations")
payments=$(q "select count(*) from payments_payment")
newest=$(q "select coalesce(to_char(max(created_at) at time zone 'Africa/Nairobi', 'YYYY-MM-DD HH24:MI'), 'none') from payments_payment")
[ "$migrations" -gt 0 ]
smpay_alert "Restore test OK: $from restored, $payments payments, newest $newest."
