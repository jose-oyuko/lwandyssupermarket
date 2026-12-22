# CLAUDE.md

@AGENTS.md

## Handoff notes (22 Dec 2026)

- Repo: github.com/jose-oyuko/lwandyssupermarket. Phase 0 code is pushed. CI and first deploy not yet confirmed.
- Local dev works on the owner's Windows PC.
- Next: finish Phase 0 by deploying to the VPS. Then Phase 1.
- The owner prefers targeted snippets naming the file and location over full rewrites.
- Domain: considering one from HostPinnacle (domain only) pointed at the VPS. Not yet confirmed as bought.

## The VPS is shared with a trading app (do not disturb it)

Read from github.com/jose-oyuko/quotex_trade_engine (compose.yaml, compose.public.yaml,
docker/Caddyfile, docs/DEPLOY_VPS_DOCKER.md). Confirm against the live server before changing anything.

- Linode, Ubuntu, 1 GB RAM. Its docs add 2 GB of swap.
- Checkout at `~quotex/quotex_trade_engine`, deployed with `git pull` and `docker compose up -d --build`.
- Its app listens on `127.0.0.1:8000`, memory limit 512 MB. We use `127.0.0.1:8001`.
- Its Caddy runs in Docker in the same compose project, on ports 80, 443 and 443/udp.
- Caddy has `admin off`, so `caddy reload` does not work. Recreate the container instead.
- Its Caddyfile is `docker/Caddyfile` in that repo, mounted read-only. Change it through git there.

## Connecting our app to that Caddy

Use a dedicated network, so our app and the trading app cannot reach each other.
README.md (section 5 of server setup) now follows these steps.

1. On the server: `docker network create web-proxy`
2. In the trading repo, `compose.public.yaml`, service `caddy`, under `networks:` add `web-proxy: {}`
   (keep the `edge` entry and its fixed address). In the top-level `networks:` add:

       web-proxy:
         external: true

3. In the trading repo, at the end of `docker/Caddyfile`:

       pay.example.co.ke {
           reverse_proxy smpay-web:8000
       }

4. In `/opt/smpay/.env`:

       PUBLIC_BASE_URL=https://pay.example.co.ke
       COMPOSE_FILE=compose.yaml:compose.caddynet.yaml
       CADDY_NETWORK=web-proxy

5. Point the hostname's DNS A record at the server before the next step.
6. Validate, then recreate only Caddy (in the trading repo folder):

       docker run --rm -e PUBLIC_HOST=check.example -v "$PWD/docker/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2.11.8-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
       docker compose up -d --no-deps --force-recreate caddy
