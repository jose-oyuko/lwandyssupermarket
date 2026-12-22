# Till helper

Plan and rules: `AGENTS.md`. Current state: Phase 0 (skeleton, Docker, CI/CD).

## Run locally

    docker compose -f compose.dev.yaml up --build     # http://localhost:8000
    docker compose -f compose.dev.yaml run --rm web python manage.py test

## How the two apps share the VPS

    Internet :80/:443 -> Caddy (the one you already have)
                           |- existing site block  -> existing app (unchanged)
                           |- name.duckdns.org     -> smpay-web (127.0.0.1:8001) -> smpay-db

Only Caddy listens on ports 80 and 443. It picks the app by hostname, so this app
needs its own hostname. Without a domain, use a free DuckDNS name pointed at the
server's IP. Let's Encrypt then gives it HTTPS, which payment callbacks need.
Buy a domain before registering live callback URLs, so they do not change later.

## One-time server setup

### 1. Look first

    free -h; swapon --show; df -h; uname -m
    docker --version; docker compose version    # need Docker 25 or newer
    docker ps; docker stats --no-stream
    systemctl is-active caddy                   # "active" = Caddy is on the host

`uname -m` should say `x86_64` (CI builds for that).

### 2. Add swap if there is none (1 GB RAM is tight)

    sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
    sudo mkswap /swapfile && sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

### 3. Deploy user and folder

    sudo adduser --disabled-password --gecos "" deploy
    sudo usermod -aG docker deploy              # note: docker access is root-level
    sudo install -d -o deploy -g deploy -m 750 /opt/smpay

On your own computer create a key, then add `smpay_deploy.pub` to
`/home/deploy/.ssh/authorized_keys` on the server:

    ssh-keygen -t ed25519 -f smpay_deploy -N ""

### 4. Settings

Copy `deploy/.env.example` to `/opt/smpay/.env`, fill in the first three values,
then `chmod 600` it and make `deploy` its owner.
If Caddy runs in Docker, also set `COMPOSE_FILE` and `CADDY_NETWORK`
(find the network with `docker inspect <caddy-container> -f '{{json .NetworkSettings.Networks}}'`).

### 5. Hostname and Caddy

Create the DuckDNS name, then ADD the matching block from `deploy/Caddyfile.example`
to your existing Caddyfile. Back it up, validate, then reload:

    # host install
    sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
    # Docker install
    docker exec <caddy-container> caddy validate --config /etc/caddy/Caddyfile
    docker exec <caddy-container> caddy reload --config /etc/caddy/Caddyfile

Until the first deploy, the new hostname returns a 502. The existing app is unaffected.

## CI/CD

Every push and pull request runs the tests. A push to `main` also builds the image
and stores it in GitHub's registry (ghcr.io). The VPS only downloads it.

In the GitHub repository, under Settings > Secrets and variables > Actions:

| Type | Name | Value |
|---|---|---|
| Secret | `VPS_HOST` | server IP |
| Secret | `VPS_USER` | `deploy` |
| Secret | `VPS_SSH_KEY` | contents of `smpay_deploy` (private key) |
| Secret | `VPS_KNOWN_HOSTS` | output of `ssh-keyscan -t ed25519 <server IP>` |
| Variable | `DEPLOY_ENABLED` | `true`, once the server is ready |

Check the scanned key against the server's own:
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

After deploying, open the site. It should say **Live connection: working**, which
proves HTTPS and websockets get through Caddy.

## Rollback

    /opt/smpay/deploy.sh ghcr.io/<owner>/<repo>:<older commit sha>

A private image needs `docker login ghcr.io` first unless it is still on the server.
Rollback changes the code only, not the database. A dump is saved in
`/opt/smpay/backups` before every deploy.
