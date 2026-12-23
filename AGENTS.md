# AGENTS.md: Supermarket payment helper

Single source of truth for this project. Read it all before changing code.

## 1. How agents must work

1. Every phase ends in a deployable state: merged to `main`, green in CI, deployed to the VPS.
2. Work on ONE phase at a time, in order (section 13). Do not start the next until every "Done when" item passes.
3. Write tests with the code. Run the full test suite before marking a task done.
4. Tick the task boxes in this file and add a line to the progress log (section 15).
5. Do not invent API fields, URLs or result codes for Daraja or KCB Buni. Use the official portal specs. If something is marked VERIFY, confirm it first or ask the owner.
6. Never read, print, log or commit `.env`. Only edit `.env.example`, with empty values. The owner fills in real values.
7. Never call production payment APIs from tests or development.
8. If a task conflicts with a money rule (section 6), stop and ask.
9. Ask before adding a dependency or a service not listed here.

## 2. What we are building

A responsive web app that runs beside the supermarket's existing POS. Cashiers send an STK push from a phone or PC, then settle (claim) the payment once it is paid. The POS still records sales. There is no POS integration.

Payment channels (**KCB is first priority and the default**):

| Channel code | What it is | Provider |
|---|---|---|
| `kcb` | KCB paybill (default) | KCB Buni |
| `mpesa_paybill` | The business's own M-Pesa paybill | Safaricom Daraja |
| `mpesa_till` | M-Pesa Buy Goods till | Safaricom Daraja |

A channel is enabled only when all its settings are present. Disabled channels are hidden.

## 3. Decisions already made

- Required fields for a payment: **amount and phone number**. POS receipt number is optional.
- Admins can do everything a cashier can, plus administration.
- No authenticator app or second factor for anyone.
- Each cashier uses their own device. No shared-device user switching.
- A payment can be claimed once only.
- No reversals or money sent out from this app.
- Keep it small: one app, one database, no Redis, Celery or microservices.
- Docker from the start. Images are built in CI, never on the VPS (1 GB, shared with another app).
- The VPS's existing Caddy is the only public web server. No Nginx.
- Live payment status is pushed over websockets.
- Passwords: 6 characters minimum, for every role.

## 4. Stack and layout

Django on ASGI (Uvicorn, one worker), Django Channels, PostgreSQL, Django templates with HTMX, Docker Compose behind the existing Caddy, GitHub Actions, images in ghcr.io. ServeStatic serves static files. A systemd timer on the VPS runs the sweep command inside the web container every minute. Money is stored as whole shillings (integer). Times are stored in UTC and shown in Africa/Nairobi.

```
config/          settings (base, dev, prod), urls
core/            home, health check, websocket plumbing
accounts/        users, roles, login, PIN lock
payments/        models, claim service, views, jobs
payments/providers/
    base.py      shared interface
    daraja.py    mpesa_till and mpesa_paybill
    kcb.py       kcb
    fake.py      for development and tests
disputes/
reports/         shift totals, reconciliation
audit/
templates/  static/
deploy/          production compose, deploy.sh, Caddy example, .env.example
```

Provider interface (the rest of the app uses only this):

```
initiate(payment) -> accepted | rejected | unknown, request_id
query(payment)    -> paid | failed | pending | unsupported
parse_stk_callback(body)   -> request_id, outcome, receipt, amount
parse_payment_notice(body) -> receipt, amount, phone, paid_at
verify_request(request)    -> bool
```

## 5. Data model

**User**: username, password hash, PIN hash, role (`admin` | `cashier`), is_active, must_change_password, failed_attempts, locked_until. Never deleted.

**Payment**: channel, source (`stk` | `manual`), amount, phone, status, request_id, receipt, result_code, initiated_by (null for manual), claimed_by, claimed_at, pos_receipt_no (optional), form_token, created_at, paid_at.
- Unique (channel, request_id) when request_id is present.
- Unique receipt when present, across all channels.
- Unique form_token. amount > 0.

**Dispute**: payment, raised_by, reason, status, decision, resolved_by. One open dispute per payment.

**AuditLog**: actor, action, object, before, after, time. Insert only.

**RawCallback**: provider, type, headers, raw body, source IP, received_at, processed_at, error.

### Payment states

| Status | Meaning | Can move to |
|---|---|---|
| INITIATING | Saved, provider not yet answered | PENDING, FAILED, UNCONFIRMED |
| PENDING | Prompt sent | PAID, FAILED, UNCONFIRMED |
| UNCONFIRMED | No clear answer | PAID, FAILED |
| FAILED | Cancelled, rejected or timed out by provider | PAID, only with proof of a receipt |
| PAID | Money received | nothing |

Claim state is separate: unclaimed (`claimed_by` empty) or claimed.

## 6. Money rules (never break these)

1. Only a PAID payment can be claimed.
2. Claim with one conditional update. Zero rows updated means refuse:
   ```sql
   UPDATE payment SET claimed_by = :user, claimed_at = now(), pos_receipt_no = :receipt_or_null
   WHERE id = :id AND status = 'PAID' AND claimed_by IS NULL
     AND (initiated_by IS NULL OR initiated_by = :user);
   ```
3. An STK payment is reserved for its initiator. Only an admin can reassign or release a claim, with a written reason, logged.
4. A timeout or network error never means FAILED. Use UNCONFIRMED.
5. Never retry an STK initiate automatically. It could charge the customer twice.
6. Block a new push while one is unresolved for the same phone.
7. Processing the same callback twice changes nothing.
8. Save the raw callback before processing it.
9. An amount mismatch is never auto-accepted. Flag it for the admin.
10. No payment, claim, dispute or audit row is ever deleted.
11. Every view checks role and ownership on the server.
12. A dispute involving an admin goes to another admin. If there is only one, allow it and flag it on the daily report.

Because the POS receipt number is optional, the app cannot prove which sale every payment covered. Reports must show how many claims have no receipt number and flag receipt numbers used on more than one payment (split payments are allowed).

## 7. Integrations

### 7.1 Environment variables

The full list is in `deploy/.env.example`. Settings for the KCB channel come first; `DEFAULT_CHANNEL=kcb`.
`PAYMENT_PROVIDER_MODE` is `fake | sandbox | production`. A deployed server may use `fake` only before go-live, and every page must then show a clear TEST MODE banner.

### 7.2 Daraja

- APIs: authorization, M-Pesa Express, M-Pesa Express query, C2B register URL, Pull Transactions.
- Till: `CustomerBuyGoodsOnline`, BusinessShortCode = store/head office number, PartyB = till. Paybill: `CustomerPayBillOnline`, both = paybill. VERIFY with Safaricom.
- Cache the access token until shortly before expiry.
- Callback checks: secret path, Safaricom IP allow-list (VERIFY current list), known request ID, matching amount.
- VERIFY: whether query returns the receipt (assume not), result codes, what C2B sends as phone number, callback URL restrictions.
- Confirmed 2026-12-23 from the portal docs (saved in `docs/daraja/`, not committed): token, STK request and callback fields, TransactionType per channel, AccountReference 12 / TransactionDesc 13 characters, query returns ResultCode and no receipt, result codes 0, 1, 1001, 1019, 1025, 1032, 1037, 2001, 9999. Not in the docs: callback source IPs (ask Safaricom; required for production), the reply to a callback, the query's in-progress answer (treated as still pending), and the till BusinessShortCode (still VERIFY).
- C2B and Pull Transactions, from the same docs: register URL v2 (ShortCode, ResponseType, ConfirmationURL, ValidationURL), confirmation fields (TransID, TransTime, TransAmount whole shillings, BusinessShortCode, masked MSISDN like `2547 ***** 126`), URLs must avoid the words mpesa, safaricom, exe, cmd, sql, query; registration is one-time in production. Pull: register (1000 / 1001), query by ShortCode, StartDate, EndDate, OffSetValue, last 48 hours, production only. VERIFY: the reply to a confirmation (we send ResultCode 0), the shortcode a till uses for C2B, the time zone of TransTime, trxDate and the Pull dates (Kenyan time assumed), what is sent to the Pull CallBackURL (kept unprocessed for reading).
- Matching (7.5) as built: a notice whose receipt is already on a payment changes nothing. A new manual payment is held (not claimable) while a push on the same channel for the same amount, sent before it in the last 24 hours, is still open or paid without a receipt. When that push's result brings the same receipt, the two are merged: the push keeps the receipt and stays reserved for its cashier; the manual row is kept, marked merged, never claimable and must be left out of totals. The hold is released automatically when no such push remains; otherwise an admin merges or releases it with a reason.

### 7.3 KCB Buni

Based on a community guide (https://github.com/jtnafrica/Kcb-Buni-Api-s), so VERIFY everything against the Buni portal before coding.

- Token: OAuth client credentials at `KCB_TOKEN_URL`.
- STK push: `POST {KCB_BASE_URL}/mm/api/request/1.0.0/stkpush` with phoneNumber (2547... or 2541...), amount (string), invoiceNumber, sharedShortCode, orgShortCode, orgPassKey, callbackUrl, transactionDescription (13 characters max).
- A successful response only means the request was accepted.
- Manual payments arrive as Instant Payment Notifications. Verify the `Signature` header (SHA256withRSA over the raw body) with KCB's public key.
- VERIFY: IPN payload and reply format, whether an STK status query exists, how the invoice number must be formed, whether KCB retries callbacks.
- If no status query exists, `query` returns `unsupported` and the payment stays UNCONFIRMED until a callback, IPN or admin statement check settles it.
- Go-live needs KCB approval (request letter to buni@kcbgroup.com).

If the "KCB paybill" is the business's own shortcode with its own Daraja passkey, configure it as `mpesa_paybill` instead.

### 7.4 Callback URLs

```
/hooks/{CALLBACK_SECRET}/d/stk
/hooks/{CALLBACK_SECRET}/d/c2b
/hooks/{CALLBACK_SECRET}/b/stk
/hooks/{CALLBACK_SECRET}/b/ipn
```

Keep provider names out of the URLs.

### 7.5 Matching

A push can also arrive as a manual notice, possibly first. Merge by receipt number. Hold a new manual payment from claiming while an unresolved push on the same channel with the same amount could explain it. If still unclear, the admin decides.

## 8. Authentication

- Django auth with Argon2. Admin creates accounts. Temporary password must be changed at first login.
- Passwords: 6 characters minimum for all users. Common passwords are rejected.
- Lock the account after 5 failed logins.
- Screen locks after 2 idle minutes, opens with a PIN. 3 wrong PINs require the password. Sessions end after 12 hours.
- PIN only unlocks an existing session. It is not a login.
- Disable or password reset ends sessions at once.
- Secure, HttpOnly, SameSite cookies and CSRF protection.
- Mask phone numbers on screen and in logs.

## 9. Endpoints

| Method and path | Purpose | Who |
|---|---|---|
| POST /login, /logout, /unlock | Session | all |
| POST /payments/stk | amount, phone; optional channel, pos_receipt_no | cashier, admin |
| WS /ws/payments/{id}/ | Live status | initiator, admin |
| GET /payments/{id}/status | Fallback if the socket fails | initiator, admin |
| GET /payments/unclaimed | Manual payments | cashier, admin |
| POST /payments/{id}/claim | Settle, optional pos_receipt_no | cashier, admin |
| GET /payments/history | Own, or all for admin | cashier, admin |
| POST /payments/{id}/dispute | Raise dispute | cashier, admin |
| POST /disputes/{id}/resolve | Decide | admin |
| /users | Add, disable, reset | admin |
| POST /reports/reconcile | Upload statement | admin |

## 10. Screens

Design for the phone first, then widen for PC.

- New payment: amount and phone with numeric keypads; receipt number tucked under "optional"; channel picker only when more than one is enabled; big Send button.
- Status: opens a websocket as soon as the push is submitted (section 10.1); Pending, Paid, Failed, Unconfirmed; Settle button when paid.
- Unclaimed and history: cards on phone, tables on PC, search by amount, time or receipt.
- Shift summary; admin: disputes, users, reports, audit log.

### 10.1 Live status over websockets

1. After submit, the status screen opens `/ws/payments/{id}/`.
2. The server checks login, ownership (or admin) and Origin before accepting.
3. On connect it sends the current status, so a result that arrived earlier is not missed.
4. A status change is saved first, then announced with PostgreSQL `NOTIFY` after commit. The web process `LISTEN`s and forwards it to that payment's channel group (in-memory channel layer). This also covers changes made by the sweep command, which is a separate process. No Redis.
5. The message carries only payment id and status. The database is the truth.
6. If the socket drops, the screen reconnects and polls every 3 seconds until it does.
7. One worker only. Revisit the design before adding more.

## 11. Testing

Must be covered: two users claiming at once, double tap on Send, duplicate callback, late callback after UNCONFIRMED, amount mismatch, manual notice arriving before STK callback, bad KCB signature, role and ownership checks, missing channel settings, websocket refused for another cashier's payment, status already final when the socket connects, socket drop falling back to polling.

## 12. Deployment

See `README.md`. Push to `main` runs tests, builds the image, then `deploy/deploy.sh` on the VPS pulls it, dumps the database, migrates, restarts and restores the previous image if unhealthy. Migrations must stay compatible with the previous version, because rollback does not undo them. Service names stay prefixed `smpay-` to avoid clashing with the other app on the Caddy network.

## 13. Phases

Every phase also requires: tests pass in CI, deployed to the VPS, existing app still working.

### Phase 0: Skeleton, Docker, CI/CD
- [x] Django project, split settings, custom user model, PostgreSQL
- [x] Dockerfile, dev and production compose, deploy script, CI/CD workflow
- [x] Health check, base responsive template, HTMX, websocket ping, tests, README
- [ ] Owner: server setup, GitHub secrets, first deploy

Done when: a push to `main` deploys itself and the site shows "Live connection: working".

### Phase 1: Accounts and audit
- [x] Roles and lockout fields on the existing custom user
- [x] Login, forced password change, lockout, PIN lock
- [x] Admin user management, audit log, command to create the first admin

Done when: section 8 is tested and a disabled user loses access at once.

### Phase 2: Payments, claims and live status with the fake provider
- [x] Payment model, state transitions, provider interface, `fake.py`
- [x] New payment, status, claim and history screens
- [x] Websocket status (10.1), TEST MODE banner

Done when: the whole flow works on phone and PC, updates arrive without refreshing, and concurrent claim tests pass.

### Phase 3: KCB STK push (default channel)

**Deferred (owner, 2026-12-23):** the KCB Buni developer portal is down, so the VERIFY items cannot be confirmed. Phase 4 goes ahead first; come back to this phase when the portal works.
- [ ] Confirm the VERIFY items in 7.3
- [ ] `kcb.py`, callback endpoint, raw callback storage

Done when: UAT success, cancel and failure all end in the right state.

### Phase 4: Missing and late callbacks
- [x] Sweep command that marks UNCONFIRMED and queries where the provider supports it
- [x] systemd timer files, admin list of unresolved payments

Done when: with callbacks switched off, payments still resolve or are clearly flagged.

### Phase 5: M-Pesa paybill and till
- [x] `daraja.py`, callback endpoint, channel picker with KCB selected by default (sandbox runs pending: need the domain)

Done when: sandbox success, cancel and wrong PIN end in the right state, and KCB tests still pass.

### Phase 6: Manual payments
- [ ] KCB IPN with signature check (first). Deferred with phase 3: the Buni portal is down.
- [x] C2B confirmation and URL registration command, Pull Transactions recovery
- [x] Matching (7.5), unclaimed screen

Done when: a manual payment appears once, is claimable once, and no payment is duplicated.

### Phase 7: Shifts, disputes, reports
- [x] Shift totals, disputes, reassignment
- [ ] Statement upload per channel (ask the owner for a sample file of each). Waiting for the owner's sample files.
- [x] Daily report: mismatches, unclaimed, claims without receipt number, repeated receipt numbers (statement mismatches come with the upload)

Done when: a seeded statement with known errors is reported correctly.

### Phase 8: Hardening
- [x] Rate limits, longer HSTS, off-server backups with a restore test, alerts (server install with the first deploy)

Done when: a backup restores.

### Phase 9: Pilot
- [ ] Small real payments on every enabled channel
- [ ] One counter for one week, then roll out

Done when: the pilot week reconciles with no unexplained shillings.

## 14. Open questions for the owner

- [ ] Is the KCB paybill the shared 522522 with an account number, or the business's own shortcode?
- [ ] Store number and till number for the M-Pesa till?
- [x] Is there a second admin for disputes involving the admin? One or more. With another active admin, they decide; with only one, that admin decides and it is flagged on the daily report.
- [ ] Who has the M-PESA Business Portal admin or manager username?
- [ ] Domain name, before live callback URLs are registered?
- [x] Does Caddy on the VPS run in Docker or on the host? Docker, in the trading app's compose project (see CLAUDE.md).
- [ ] KCB Buni account and go-live request: start now, approval can take time.

## 15. Progress log

| Date | Phase | What changed |
|---|---|---|
| 2026-12-21 | Planning | Plan written |
| 2026-12-22 | 0 | Docker and CI/CD moved first, KCB prioritised, websockets added, 6-character passwords. Skeleton built; 4 tests pass locally. Image build and deploy not yet run. |
| 2026-12-22 | 0 | README and deploy examples switched to the shared `web-proxy` network with the trading app's Docker Caddy. Tests, migration check and prod deploy check pass in Docker. `main` created so CI runs. Server setup and first deploy still with the owner. |
| 2026-12-23 | 1 | Owner approved starting Phase 1 while Phase 0's deploy waits for the domain. Accounts and audit built on branch `phase-1-accounts`: roles, login lockout (5 failures, 15 min, admin reset unlocks), forced password change, PIN (4-6 digits) screen lock after 2 idle min with 3 tries, 12-hour sessions, admin user screens, insert-only audit log (DB trigger), `create_admin` command. 45 tests pass. Not yet deployed. |
| 2026-12-23 | 2 | Built on branch `phase-2-payments` (stacked on phase 1). Payment and RawCallback models with DB constraints (one open push per phone, claim only if PAID, no deletes via trigger). Provider interface and fake provider; one callback pipeline (raw saved first, idempotent, amount mismatch flagged). Claim is one conditional UPDATE. Websocket status via Postgres NOTIFY/LISTEN, polling fallback. TEST MODE banner and simulate buttons. Max amount 250,000 is a VERIFY setting. 97 tests pass; end-to-end check on the dev server, including a change from another process. Not yet deployed. |
| 2026-12-23 | 3 | Deferred by the owner: KCB Buni portal down. |
| 2026-12-23 | 4 | Built on branch `phase-4-sweep` (stacked on phase 2). Owner: UNCONFIRMED means the answer is not known yet and should normally clear within a minute by asking the provider. Sweep (every minute, systemd timer): asks after 30 s, UNCONFIRMED after 90 s, keeps asking for 24 h, never re-sends; INITIATING stuck 2 min becomes UNCONFIRMED; early callbacks retried. A query saying paid marks PAID without a receipt; a later callback adds it. "Check status now" button. Admin unresolved list and decisions (failed, or paid with receipt and amount received), reason required and audited. Dev port moved to 8090 (Windows reserved 8742); dev database reset. 119 tests pass. Not yet deployed. |
| 2026-12-23 | 5 | Built on branch `phase-5-daraja` (stacked on phase 4) from the official portal docs, read through the portal's own data endpoint. Daraja provider for till and paybill: cached token, STK push, query, callback parsing; `/hooks/{secret}/d/stk` saves raw first, checks the secret, Safaricom addresses when listed, known request id and amount. Production needs DARAJA_CALLBACK_IPS. `daraja_check` command tests credentials. Tests use the documentation's own samples; 149 pass. Owner chose to wait for the domain for live sandbox callbacks, so the done-when sandbox runs are still to do. |
| 2026-12-23 | 6 | Built on branch `phase-6-manual` (stacked on phase 5) from the official C2B and Pull Transactions docs. KCB IPN deferred with phase 3. `/hooks/{secret}/d/c2b` confirmation (plus validation and Pull callback endpoints that only keep the body); manual payments merged by receipt, held while a matching push is open, merged automatically when the push's result shows the same receipt, admin merge or release with reason. Unclaimed screen (refreshes every 10 s, search, TEST MODE "customer pays"). `daraja_register` (C2B URLs, Pull) and `pull_transactions` commands. Migration adds `merged_into`, two flags and a wider phone field (compatible with phase 5). 192 tests pass. Not yet deployed. |
| 2026-12-23 | 7 | Built on branch `phase-7-reports` (stacked on phase 6). Owner: a shift is a cashier's day (midnight to midnight, Kenyan time); dispute decisions are move to another cashier, release the settlement, or reject; one or more admins (rule 12 as written). Disputes (one open per payment, never deleted, decided with a reason, audited): moving a settled payment changes who settled it; moving an unsettled push changes whose it is to settle. Shift page (own day; admin picks anyone) and admin daily report (paid, settled, per cashier, flags, held, unresolved, unsettled, no POS number, repeated POS numbers, self-decided disputes). Merged copies never counted. Statement upload waits for sample files. 221 tests pass. Not yet deployed. |
| 2026-12-23 | 8 | Built on branch `phase-8-hardening` (stacked on phase 7). Owner chose Backblaze B2 for backups and a Telegram bot for alerts. Rate limits in the cache (no dependency), HSTS one year. Nightly `backup.sh` (pg_dump, checked, gpg AES256 with a passphrase, rclone to B2, 14 kept locally) and weekly `restore-test.sh` (newest B2 copy restored into a throwaway no-network container and checked), both with systemd timers and alerts. App alerts from the sweep (unconfirmed 10 min, flags and holds, unmatched messages; repeated every 6 h). `/healthz/full` plus a GitHub Monitor workflow every 15 min. Deploy alerts on rollback. Fixed: deploy.sh was not executable, so CI now runs it with bash. Backup and restore proven locally against the dev database (stand-in for B2); 238 tests pass. Server install waits for the first deploy. |
