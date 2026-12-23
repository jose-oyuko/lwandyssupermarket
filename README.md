# Till helper

Plan and rules: `AGENTS.md`. Current state: Phase 0 (skeleton, Docker, CI/CD).

## Run locally

    docker compose -f compose.dev.yaml up --build     # http://localhost:8090
    docker compose -f compose.dev.yaml run --rm web python manage.py test
    docker compose -f compose.dev.yaml run --rm web python manage.py create_admin <username>

If port 8090 is refused on Windows, Hyper-V may have reserved it
(`netsh interface ipv4 show excludedportrange protocol=tcp`). Change the port in
`compose.dev.yaml` to one outside those ranges.

### Test mode

With `PAYMENT_PROVIDER_MODE=fake` no money moves and every page shows a TEST MODE banner.
`FAKE_CHANNELS` picks the channels offered. After sending a payment, the status page has
buttons to play the customer's part: pays, cancels, wrong amount, no answer. The Unclaimed
page has a "Customer pays" form for money sent without a push.

### M-Pesa sandbox (Daraja)

The Daraja docs used are in `docs/daraja/` (not committed). In `.env`: `PAYMENT_PROVIDER_MODE=sandbox`,
`PUBLIC_BASE_URL`, `CALLBACK_SECRET`, and the `MPESA_TILL_*` or `MPESA_PAYBILL_*` values from your
sandbox app (the docs' test shortcode is 174379). Check them without sending money:

    docker compose -f compose.dev.yaml run --rm web python manage.py daraja_check mpesa_till

Callbacks need a public https address, so full sandbox runs happen on the server.

### Customer pays without a push (C2B)

Register the confirmation URL once per channel (on the server, after the domain works).
Safaricom blocks URLs containing mpesa, safaricom, exe, cmd, sql or query, so the
`CALLBACK_SECRET` must not contain those; the command checks. In production this is a one-time
call (changing it later needs a deletion on the Daraja portal), so it asks for `--yes`.

    docker compose exec smpay-web python manage.py daraja_register mpesa_paybill
    docker compose exec smpay-web python manage.py daraja_register mpesa_till --shortcode <number>

For a till, the command uses the store number unless `--shortcode` is given (VERIFY which one
Safaricom expects). Payments missed while the server was down can be recovered from the last
48 hours with Pull Transactions (production only: register once with
`daraja_register <channel> --pull --nominated-number 07XXXXXXXX`, then):

    docker compose exec smpay-web python manage.py pull_transactions mpesa_paybill --hours 6

It only adds payments that are missing; running it twice changes nothing.

## How the two apps share the VPS

    Internet :80/:443 -> Caddy (Docker, in the trading app's compose project)
                           |- trading site block  -> trading app (unchanged, 127.0.0.1:8000)
                           |- pay.<your domain>   -> smpay-web (via the web-proxy network) -> smpay-db

Only Caddy listens on ports 80 and 443. It picks the app by hostname, so this app
needs its own hostname. Let's Encrypt then gives it HTTPS, which payment callbacks need.
Have the final domain before registering live callback URLs, so they do not change later.

Caddy and `smpay-web` share a dedicated Docker network, `web-proxy`. The trading app's
own containers are not on it, so the two apps cannot reach each other.
`smpay-web` is also published on `127.0.0.1:8001` for checks from the server itself.

Caddy belongs to the trading app: its Caddyfile is `docker/Caddyfile` in the
`quotex_trade_engine` repo, mounted read-only, and it runs with `admin off`
(so `caddy reload` does not work; the container is recreated instead).
Change it only through git in that repo, and check the live server first.

## One-time server setup

### 1. Look first

    free -h; swapon --show; df -h; uname -m
    docker --version; docker compose version    # need Docker 25 or newer
    docker ps; docker stats --no-stream          # note the trading app's Caddy container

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

Copy `deploy/.env.example` to `/opt/smpay/.env` and fill in the first three values
(`PUBLIC_BASE_URL=https://pay.<your domain>`). Keep these two lines as given:

    COMPOSE_FILE=compose.yaml:compose.caddynet.yaml
    CADDY_NETWORK=web-proxy

Then `chmod 600` it and make `deploy` its owner.

### 5. Shared network, hostname and Caddy

1. Create the shared network: `docker network create web-proxy`
2. In the trading repo, `compose.public.yaml`, service `caddy`, under `networks:` add
   `web-proxy: {}` (keep the `edge` entry and its fixed address). In the top-level
   `networks:` add:

       web-proxy:
         external: true

3. In the trading repo, add the block from `deploy/Caddyfile.example` to the end of
   `docker/Caddyfile`, with your hostname. Commit it there and `git pull` on the server.
4. Point the hostname's DNS A record at the server's IP. Wait until it resolves
   (`dig +short pay.<your domain>`), or Let's Encrypt will fail.
5. In the trading repo folder on the server, validate, then recreate only Caddy:

       docker run --rm -e PUBLIC_HOST=check.example -v "$PWD/docker/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2.11.8-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
       docker compose up -d --no-deps --force-recreate caddy

Until the first deploy, the new hostname returns a 502. Check that the trading
site still loads straight after recreating Caddy.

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

## First admin

After the first deploy, on the server:

    cd /opt/smpay && docker compose exec smpay-web python manage.py create_admin <username> --name "<Name>"

It prints a temporary password once. Log in, choose your own password, then set a PIN.
Locked out or forgot the password? Run the same command with `--reset`.

## Sweep timer

Resolves payments whose callback never came: asks the provider, marks UNCONFIRMED, and
retries early callbacks. It also releases held manual payments that no push can explain. Install once, after the first deploy, as a user with sudo:

    sudo cp /opt/smpay/systemd/smpay-sweep.service /opt/smpay/systemd/smpay-sweep.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now smpay-sweep.timer
    systemctl list-timers smpay-sweep.timer          # next run within a minute
    journalctl -u smpay-sweep.service -n 20          # "sweep: ..." lines, only when something changed

The unit files are copied to `/opt/smpay/systemd/` by every deploy.

## Alerts (Telegram)

1. In Telegram, message **@BotFather**, send `/newbot`, follow the steps and copy the token.
2. Send any message to your new bot, then open
   `https://api.telegram.org/bot<token>/getUpdates` in a browser and copy `"chat":{"id":...}`.
3. On the server, add both to `/opt/smpay/.env` (`TELEGRAM_BOT_TOKEN=`, `TELEGRAM_CHAT_ID=`)
   and redeploy (or `docker compose ... up -d`) so the app reads them.
4. In GitHub, add the same two values as repository **secrets** `TELEGRAM_BOT_TOKEN` and
   `TELEGRAM_CHAT_ID`, and a repository **variable** `MONITOR_URL` = `https://pay.<domain>`.
   The Monitor workflow then checks `/healthz/full` every 15 minutes from outside the server.

What alerts you: payments unconfirmed for 10 minutes, payments needing an admin decision,
provider messages that matched no payment (each repeated every 6 hours while unchanged),
site down or sweep stopped (from GitHub), a failed deploy, a failed backup, and the weekly
restore test (also when it passes, so silence means something is wrong).

## Backups (Backblaze B2)

Every night at 02:30 the server dumps the database, encrypts it with a passphrase and copies it
to B2 (14 copies also stay on the server). Every Sunday at 03:30 the newest B2 copy is
restored into a throwaway database to prove it works.

1. In Backblaze: create a **private** bucket (e.g. `lwandys-smpay-backups`). Under Lifecycle
   Settings choose "Keep only the last version" or a custom rule hiding files after 90 days.
2. Create an **application key** for that bucket only, with read and write (no delete).
3. On the server, as a user with sudo:

       sudo apt install -y rclone gnupg
       sudo -u deploy cp /opt/smpay/backup.env.example /opt/smpay/backup.env
       sudo -u deploy chmod 600 /opt/smpay/backup.env
       sudo -u deploy nano /opt/smpay/backup.env      # key id, key, bucket, passphrase

   Store the passphrase in your password manager too. Without it no backup can be opened.
4. Install the timers and run each once by hand:

       sudo cp /opt/smpay/systemd/smpay-backup.* /opt/smpay/systemd/smpay-restore-test.* /etc/systemd/system/
       sudo systemctl daemon-reload
       sudo systemctl enable --now smpay-backup.timer smpay-restore-test.timer
       sudo systemctl start smpay-backup.service && journalctl -u smpay-backup -n 5
       sudo systemctl start smpay-restore-test.service && journalctl -u smpay-restore-test -n 5

   The restore test should end with "Restore test OK" (and send it to Telegram).

To restore for real (e.g. a new server): install as in "One-time server setup", copy a backup
from B2 with `rclone`, decrypt it with
`gpg --decrypt -o restore.dump nightly-....dump.gpg`, start only the database
(`docker compose ... up -d smpay-db`), then
`docker compose ... exec -T smpay-db pg_restore -U smpay -d smpay --clean --if-exists --no-owner < restore.dump`
and deploy as usual.

## Security notes

- Rate limits (per user, or per address before login): login 20 per 10 minutes on top of the
  5-failure account lock, PIN unlock 10 per 5 minutes, pushes 12 per minute, status checks 10 per
  minute, settles 30 per minute, disputes 10 per 10 minutes.
- HSTS is one year. The app sees the caller's real address because Caddy replaces any
  `X-Forwarded-For` it receives from the internet and Uvicorn trusts Caddy's. The Safaricom
  address list and the rate limits depend on that; keep `trusted_proxies` out of the Caddy
  config unless a CDN is put in front.

## Rollback

    /opt/smpay/deploy.sh ghcr.io/<owner>/<repo>:<older commit sha>

A private image needs `docker login ghcr.io` first unless it is still on the server.
Rollback changes the code only, not the database. A dump is saved in
`/opt/smpay/backups` before every deploy.
