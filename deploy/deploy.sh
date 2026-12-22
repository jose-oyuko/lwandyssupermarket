#!/usr/bin/env bash
# Usage: ./deploy.sh ghcr.io/owner/repo:<tag>   (an older tag rolls the code back)
set -euo pipefail
cd "$(dirname "$0")"
image="${1:?image required}"
[ -f .env ] || { echo "Missing $(pwd)/.env"; exit 1; }

printf 'APP_IMAGE=%s\n' "$image" > release.env.new
dc() { docker compose --env-file .env --env-file "${RELEASE:-release.env.new}" "$@"; }

docker pull "$image"
dc up -d --wait smpay-db

mkdir -p backups
(umask 077; dc exec -T smpay-db pg_dump -U smpay -Fc smpay > "backups/pre-deploy-$(date +%F-%H%M%S).dump")
ls -1t backups/*.dump | tail -n +15 | xargs -r rm --

dc run --rm --no-deps smpay-web python manage.py migrate --noinput

if ! dc up -d --wait --remove-orphans; then
  echo "New version is unhealthy."
  dc logs --tail 50 smpay-web
  if [ -f release.env ]; then
    echo "Restoring the previous version."
    RELEASE=release.env dc up -d --wait
  fi
  exit 1
fi
mv release.env.new release.env
docker image prune -f >/dev/null
echo "Deployed $image"
