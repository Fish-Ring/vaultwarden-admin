# Vaultwarden Admin

[简体中文](README.md) | **English**

A self-hosted administration console for [Vaultwarden](https://github.com/dani-garcia/vaultwarden). It is served under the same domain at `/vw-admin/`, signs in with a Vaultwarden account, master password, and TOTP, and bridges Vaultwarden's official `/admin` API on the server side. It provides an Ant Design–inspired interface in Simplified Chinese and English, an audit log, and a backup center with optional encryption, scheduling, and offline decryption.

> This project is not affiliated with Vaultwarden or Bitwarden.

## Features

- **Overview**: user counts, enabled/disabled accounts, 2FA count, organization count, server / Web Vault versions, database, and runtime details.
- **User management**: search, status filters, pagination (default 50 rows; 10 / 25 / 50 / 100 / All), invite user, force sync, enable/disable, reset 2FA, revoke sessions, resend invite, remove SSO, delete (email confirmation required), and change organization role.
- **Organization management**: list, search, pagination, and delete (UUID confirmation required).
- **System settings**: dynamically parses the official `/admin` settings form, so fields follow Vaultwarden upgrades; supports save, reload, SMTP test, database backup, and reset to defaults. Secrets are write-only, and common fields have built-in Chinese labels.
- **Diagnostics & support**: version and runtime checks, browser-side network checks, and copyable support information.
- **Audit log**: records login / logout / 2FA events and every write operation, with search and pagination; passwords and key material are never logged.
- **Backup center**:
  - Backup types: `db` (consistent SQLite online snapshot) and `full` (`tar.gz` archive containing `db.sqlite3`, `attachments/`, `sends/`, `rsa_key.pem`, `config.json`, and other data files).
  - Destinations: local directory, WebDAV, and S3-compatible storage, with connection tests, deletion, pagination, and full CRUD.
  - Scheduling: manual runs, daily / weekly / interval plans, retention by count and days, SQLite lease + CAS claiming, and one catch-up run after downtime.
  - Encryption: optional streaming AES-256-GCM (`VWBK2`, compatible with legacy `VWBK1`), independent recovery key, exportable recovery key file, and a standalone `vw-decrypt` offline tool.
  - Upload & restore: uploads verify remote size and retry automatically; large files upload in chunks (8 MiB default); backups from history or uploads are staged and validated, then restored via a restricted host helper that snapshots current data first and rolls back automatically on failure.
  - Notifications: SMTP and Webhook, with failure / partial-failure / success notifications and a test send action.
- **Login & security**:
  - Vaultwarden account + master password + authenticator (TOTP).
  - Server-side revocable sessions, sign out of all devices, and SQLite-backed login rate limiting (hard IP limit + progressive account delay).
  - 2FA uses a 5-minute server-side challenge storing only the master password hash; the browser does not keep the master password.
  - `ADMIN_TOKEN` is used only on the server and never returned to the browser; Vaultwarden supports an Argon2id PHC token hash.
  - Strict CSP, security headers, same-origin checks for `/admin` writes, and audit logging.

## Architecture

```text
Browser
  │ HTTPS
  ▼
Nginx (same domain)
  ├─ /vw-admin/* ──► vw-admin-gateway (127.0.0.1:8090) ──► Vaultwarden (127.0.0.1:8080)
  │                    │  official /admin with ADMIN_TOKEN
  │                    ├─ admin.sqlite3      sessions / rate limits / audit / challenges
  │                    ├─ backups.sqlite3    destinations / plans / runs / notifications
  │                    └─ backup.key, backup-config.key
  ├─ /admin, /admin/* ─► vw-admin-gateway ──► Vaultwarden official admin (fallback)
  └─ /* ───────────────► Vaultwarden (127.0.0.1:8080)

One-click restore:
vw-admin-gateway ──Unix socket + shared token──► vw-restore-helper (host, systemd, root)
                                                   └─ vw-restore: validate → snapshot
                                                      → stop/replace → start → health
                                                      → rollback on failure
```

- The gateway runs `gunicorn -w 1 --threads 8`; the backup scheduler polls inside the gateway process. Multiple workers are protected by SQLite leases and CAS claiming.
- The browser only receives a signed cookie containing a random session ID; sessions are stored server-side in `admin.sqlite3`.
- The restore helper only accepts `ping` / `status` / `restore`, validates the shared token and staged file path, and never exposes the Docker socket to the gateway container.

## Requirements

- Vaultwarden `1.38+` (tested with `1.38.0`) with a **SQLite** backend; no Redis required.
- Docker with the Compose plugin.
- Nginx (or another reverse proxy).
- One-click restore requires Linux with `systemd`, `python3`, `curl`, and a root-run `vw-restore` script; the helper is optional if you do not use in-console restore.
- The gateway container runs as `1000:1000` by default. Make sure the mounted Vaultwarden data directory, gateway data directory, and local backup directory are readable/writable by UID/GID `1000` (the official Vaultwarden image normally stores data as `www`, i.e. `1000:1000`).

## Quick start

The examples assume:

- Vaultwarden lives in `/opt/vaultwarden`, data in `/opt/vaultwarden/data`, listening on `127.0.0.1:8080`.
- The gateway lives in `/opt/vw-admin-gateway`, listening on `127.0.0.1:8090`.
- Local backups live in `/opt/backups/vaultwarden`.

Adjust `docker-compose.yml`, the gateway `.env`, the helper configuration, and `deploy/vw-restore` if your paths differ.

### 1. Prepare Vaultwarden and the admin token

1. Finish Vaultwarden setup and register the admin account, then disable public signups (`SIGNUPS_ALLOWED=false`).
2. Set `ADMIN_TOKEN` for the official admin page. Argon2id PHC hashing is recommended:

```bash
docker run --rm -it vaultwarden/server:1.38.0-alpine /vaultwarden hash
```

Keep two values:

- **Original plaintext token**: put it in the gateway `.env` as `ADMIN_TOKEN`; the gateway uses it to sign in to Vaultwarden's official `/admin`.
- **PHC hash**: put it in the Vaultwarden `.env`, wrapped in **single quotes** so Docker Compose does not interpolate `$`:

```dotenv
ADMIN_TOKEN='$argon2id$v=19$m=65536,t=3,p=4$...'
ADMIN_RATELIMIT_MAX_BURST=20
ADMIN_RATELIMIT_SECONDS=300
ADMIN_SESSION_LIFETIME=120
```

> A plaintext `ADMIN_TOKEN` in Vaultwarden still works, but the official admin page warns that it is insecure. When rotating the token, update both the Vaultwarden hash and the gateway's plaintext token, then restart both containers.

See [`deploy/vaultwarden-compose.yml`](deploy/vaultwarden-compose.yml) for an example Vaultwarden setup:

```bash
cd /opt/vaultwarden
docker compose up -d
```

### 2. Configure the gateway

Clone the repository and create the environment file:

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vw-admin-gateway
cd /opt/vw-admin-gateway
cp .env.example .env
chmod 600 .env
```

Edit `.env`:

```dotenv
SECRET_KEY=<openssl rand -hex 32>
ADMIN_TOKEN=<the original plaintext token matching Vaultwarden's ADMIN_TOKEN>
ADMIN_EMAIL=admin@example.com
VW_INTERNAL_URL=http://127.0.0.1:8080
BASE_PATH=/vw-admin
COOKIE_SECURE=1
SESSION_MAX_AGE=28800
BRAND_NAME=Vaultwarden Admin
BRAND_SHORT=V
RESTORE_HELPER_SOCKET=/app/data/restore-helper/helper.sock
RESTORE_HELPER_TOKEN=<openssl rand -hex 32>
```

Notes:

- `ADMIN_EMAIL` is the allowlist for console sign-in. **Leaving it empty disables the check, allowing any Vaultwarden account that can sign in to access the console — not recommended.**
- `ADMIN_EMAIL` must match the admin account email in Vaultwarden; restart the gateway container after changing it.
- Use random values for `SECRET_KEY` and `RESTORE_HELPER_TOKEN` (for example `openssl rand -hex 32`) and do not reuse them.

### 3. Prepare directories and permissions

```bash
mkdir -p /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chown -R 1000:1000 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chmod 700 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
```

Ensure `/opt/vaultwarden/data` and its `db.sqlite3`, `db.sqlite3-wal`, and `db.sqlite3-shm` are readable/writable by UID `1000` (the official image normally uses `www:www`). If the host has no `www` user, use numeric IDs:

```bash
chown -R 1000:1000 /opt/vaultwarden/data
chmod 700 /opt/vaultwarden/data
```

### 4. Start the gateway

```bash
cd /opt/vw-admin-gateway
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8090/healthz
```

### 5. Configure Nginx

Include [`nginx.conf`](nginx.conf) inside the main HTTPS `server { ... }` block (or `include` it):

- `/vw-admin` redirects 301 to `/vw-admin/`; `/vw-admin/*` proxies to `127.0.0.1:8090`.
- `/admin` and `/admin/*` proxy to the gateway, which authenticates the request, then redirects to the console or falls back to the official admin page.
- `client_max_body_size 2048m`, `proxy_request_buffering off`, and 600-second timeouts support large backup uploads and restores.

```bash
nginx -t && nginx -s reload
```

> If there is a CDN / cloud proxy in front (for example, Cloudflare's free plan limits request bodies to around 100 MB), large browser uploads may be blocked. Prefer restoring from a server-side local / WebDAV / S3 destination, or connect directly to the origin.

### 6. Sign in

Open `https://<your-domain>/vw-admin/` and sign in with the Vaultwarden account matching `ADMIN_EMAIL`, its master password, and the authenticator code.

- Accounts without 2FA sign in directly; accounts with TOTP enabled go through the second step.
- Only **Authenticator (TOTP)** is supported by the gateway. Accounts with only Passkey / WebAuthn enabled must first enable an authenticator in Vaultwarden.

### 7. Optional: install the one-click restore helper

Only needed for in-console restores. The helper runs as root, but exposes only a restricted Unix socket and never exposes the Docker socket to the container.

```bash
install -m 755 deploy/vw-restore /usr/local/sbin/vw-restore
install -m 755 deploy/vw-restore-helper.py /usr/local/sbin/vw-restore-helper

cp deploy/restore-helper.env.example /opt/vw-admin-gateway/restore-helper.env
chmod 600 /opt/vw-admin-gateway/restore-helper.env
# Edit /opt/vw-admin-gateway/restore-helper.env so RESTORE_HELPER_TOKEN matches the gateway .env

install -m 644 deploy/vw-restore-helper.service /etc/systemd/system/vw-restore-helper.service
systemctl daemon-reload
systemctl enable --now vw-restore-helper
systemctl status vw-restore-helper --no-pager
```

Notes:

- Inside the gateway container the socket path is `/app/data/restore-helper/helper.sock`; on the host it is `/opt/vw-admin-gateway/data/restore-helper/helper.sock`, mapped by `/opt/vw-admin-gateway/data:/app/data`.
- The helper sets socket / state ownership to `root:1000` with socket mode `660`, directory mode `750`, and state file mode `640`; `RESTORE_HELPER_GID=1000` must match the gateway container UID/GID.
- `deploy/vw-restore` and `deploy/vw-restore-helper.py` hard-code default paths such as `/opt/vaultwarden`, `/opt/vw-admin-gateway/data/restore`, and `/root/backups/vw-restores`; update them if your layout differs.
- `deploy/vw-restore` expects a Compose service named `vaultwarden` under `/opt/vaultwarden`, and performs `docker compose stop/up vaultwarden` plus a health check against `http://127.0.0.1:8080/alive`.

## Configuration

### Gateway `.env`

| Variable | Default | Description |
| --- | --- | --- |
| `SECRET_KEY` | none (required) | Session / signing secret; use a strong random value |
| `ADMIN_TOKEN` | none (required) | Original plaintext Vaultwarden admin token, server-side only |
| `ADMIN_EMAIL` | empty | Allowlisted sign-in email; empty disables the check (not recommended) |
| `VW_INTERNAL_URL` | `http://127.0.0.1:8080` | Internal URL used by the gateway to reach Vaultwarden |
| `BASE_PATH` | `/vw-admin` | Console mount path |
| `COOKIE_SECURE` | `1` | Send session cookie only over HTTPS; set `0` for local HTTP testing |
| `SESSION_MAX_AGE` | `28800` | Session lifetime in seconds (8 hours by default) |
| `BRAND_NAME` | `Vaultwarden Admin` | Brand name shown in the UI |
| `BRAND_SHORT` | first character | Short brand badge |
| `VW_CLIENT_VERSION` | `2026.12.0` | `Bitwarden-Client-Version` sent to Vaultwarden |
| `ADMIN_DB` | `/app/data/admin.sqlite3` | Sessions, rate limits, challenges, and audit database |
| `APP_TZ` | `Asia/Shanghai` | Time zone for audit timestamps and scheduling |
| `ENABLE_BACKUP_SCHEDULER` | `1` | Enable the in-process backup scheduler |
| `ASSET_VERSION` | built-in default | Cache-busting query string for static assets |
| `RESTORE_HELPER_SOCKET` | `/app/data/restore-helper/helper.sock` | Restore helper socket inside the container |
| `RESTORE_HELPER_TOKEN` | empty | Shared token with the host restore helper |
| `RESTORE_HELPER_TIMEOUT` | `600` | Seconds to wait for a restore result |
| `RESTORE_HELPER_STATE` | `/app/data/restore-helper/last-result.json` | Restore state file (container path) |

### Backup variables

| Variable | Default | Description |
| --- | --- | --- |
| `VW_DATA_DIR` | `/vw-data` | Vaultwarden data directory (inside container) |
| `BACKUP_DATA_DIR` | `/app/data` | Gateway data directory (inside container) |
| `BACKUPS_LOCAL_ROOT` | `/backups` | Local backup root (inside container); local destinations are confined here |
| `HOST_DATA_DIR` | `/opt/vw-admin-gateway/data` | Host gateway data path (for staged restore path mapping) |
| `BACKUP_KEY_FILE` | `/app/data/backup.key` | Backup recovery key file |
| `BACKUP_CONFIG_KEY_FILE` | `/app/data/backup-config.key` | Encryption key for stored destination / notification secrets |
| `BACKUP_CONFIG_KEY` | empty | Configuration encryption master key; overrides the key file |
| `BACKUP_UPLOAD_MAX_MB` | `2048` | Maximum browser upload size for restore imports (MB) |
| `BACKUP_IMPORT_CHUNK_MB` | `8` | Chunk size for uploads (MB) |
| `BACKUP_UPLOAD_RETRIES` | `3` | Upload retry attempts for remote destinations |
| `BACKUP_UPLOAD_RETRY_DELAY` | `1.0` | Base retry delay in seconds |
| `BACKUP_SCHEDULER_POLL` | `20` | Scheduler polling interval in seconds |
| `BACKUP_SCHEDULER_LEASE_TTL` | `90` | Scheduler lease TTL in seconds |

### Restore helper environment file

| Variable | Default | Description |
| --- | --- | --- |
| `RESTORE_HELPER_TOKEN` | none (required) | Must match the gateway `.env` |
| `RESTORE_HELPER_GID` | `1000` | Group GID for the socket / state file |
| `RESTORE_HELPER_SOCKET` | `/opt/vw-admin-gateway/data/restore-helper/helper.sock` | Host socket path |
| `RESTORE_HELPER_STATE` | `/opt/vw-admin-gateway/data/restore-helper/last-result.json` | State file path |
| `VW_RESTORE_SCRIPT` | `/usr/local/sbin/vw-restore` | Restore script path |
| `VW_RESTORE_TIMEOUT` | `600` | Restore execution timeout in seconds |

## Backups, encryption, and offline restore

### Backup contents

- `db`: a consistent single-file `db.sqlite3` snapshot created via the SQLite online backup API (`DELETE` journal mode), not a raw copy of WAL files.
- `full`: `vaultwarden-full-<timestamp>.tar.gz` containing `db.sqlite3`, `attachments/`, `sends/`, `rsa_key.pem`, `config.json`, and other data files, with a root `manifest.json` (database SHA-256, file count, attachment / Send count). Rebuildable / temporary entries such as `db.sqlite3-wal/-shm/-journal`, `icon_cache`, `tmp`, and `backups` are excluded. Packing verifies that every attachment referenced by the database is present in the archive.

### Encryption and key files

- Backups use **AES-256-GCM** with a 256-bit key derived from the recovery passphrase via `scrypt (N=16384, r=8, p=1)`. New backups use the `VWBK2` 1 MiB chunked streaming format and remain compatible with legacy `VWBK1`.
- `data/backup.key` stores the configured recovery key / passphrase; `data/backup-config.key` independently encrypts WebDAV passwords, S3 Secret Keys, and notification SMTP passwords (`enc:v2:`).
- **Back up `backup.key` and `backup-config.key` when migrating or reinstalling.** Losing `backup.key` makes encrypted backups unrecoverable; losing `backup-config.key` makes stored WebDAV / S3 / SMTP credentials unrecoverable.
- The console can export `vw-backup-recovery-key.txt` (passphrase and offline decryption instructions). Keep it offline, separate from the encrypted backups.

### Offline decrypt / extract

No running console is required. Use `vw-decrypt.py` directly or the `deploy/vw-decrypt` wrapper:

```bash
# Inspect metadata
./deploy/vw-decrypt info vaultwarden-full-20261226-121024.tar.gz.enc

# Decrypt to the original .tar.gz / .sqlite3
./deploy/vw-decrypt decrypt vaultwarden-full-20261226-121024.tar.gz.enc \
  -o backup.tar.gz --key-file vw-backup-recovery-key.txt

# Decrypt, validate, and extract a data directory
./deploy/vw-decrypt extract vaultwarden-full-20261226-121024.tar.gz.enc \
  -o ./restored-data --key-file vw-backup-recovery-key.txt
```

Without Docker:

```bash
pip install cryptography
python3 vw-decrypt.py extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt
```

`extract` validates the manifest, database SHA-256, SQLite integrity, and archive path safety. Plain `.sqlite3` / `.tar.gz` files can also be passed to `info` / `extract`.

### Restore from the console

1. In **Backup Center → Restore & Import**, choose a historical backup or upload a `.sqlite3` / `.tar.gz` / `.enc` file (large files are uploaded in chunks).
2. The gateway fetches from the destination, decrypts if needed, validates hash / SQLite integrity / required tables, and creates a pre-restore snapshot.
3. Click **Restore now**. The gateway calls the host `vw-restore-helper` over the restricted Unix socket, and the helper runs `vw-restore` as root:
   - `db`: validate again → online snapshot current database to `/root/backups/vw-restores/` → stop `vaultwarden` → replace `db.sqlite3` and clean WAL/SHM → start and check `/alive`; roll back automatically on failure.
   - `full`: safely extract to a temporary directory → validate manifest and database hash → stop `vaultwarden` → save the old data directory as `data.before-restore-<timestamp>` → replace the whole data directory → start and health-check; restore the old directory automatically on failure.
4. The frontend polls restore progress. After a gateway restart, it reconciles leftover tasks from the helper's `last-result.json` so jobs do not remain stuck in `running`.

> Restoring briefly stops Vaultwarden and replaces data. Keep a verified backup and test the restore flow with non-critical data first.

## Security design

- **Admin identity**: does not rely on "first registered user". Access requires the `ADMIN_EMAIL` allowlist, successful Vaultwarden login validation, and the server-side bridge using `ADMIN_TOKEN`.
- **Sign-in flow**: the gateway validates the master password hash via Vaultwarden's `prelogin` / `token` endpoints. TOTP uses a 5-minute server-side challenge storing only the password hash, with at most 5 failed attempts.
- **Sessions**: SQLite-backed server sessions; the cookie only carries a random session ID. Supports single-device logout and logout-all; revocation is immediate, and the default lifetime is 8 hours.
- **Rate limiting**: 20 failures per IP in 5 minutes returns 429; after 3 failures on an account, a progressive 0.5–3 second delay is added without permanently locking the account.
- **Stored credentials**: WebDAV passwords, S3 Secret Keys, and SMTP passwords are encrypted with AES-256-GCM using an independent configuration key. APIs return empty values plus `has_password` / `has_secret_key`; leaving the field blank on save keeps the existing value.
- **Headers**: `/vw-admin/*` sends CSP (`script-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`, and `Cache-Control: no-store`.
- **Request validation**: write APIs require `X-VW-Admin: 1`; non-read-only requests under `/admin` validate same-origin `Origin` / `Referer`.
- **Container hardening**: non-root `1000:1000`, read-only root filesystem, `/tmp` tmpfs (`noexec,nosuid`), `cap_drop: ALL`, `no-new-privileges`, pinned base image and dependencies, and `json-file` log rotation.
- **Restore helper**: listens only on a local Unix socket, validates the shared token and staged path, and supports only `ping` / `status` / `restore`. The gateway container never receives the Docker socket.

## Tests

There are 34 `unittest` tests covering encryption/decryption, archive safety, offline decryption, sessions and rate limiting, restore state reconciliation, 2FA challenges, audit logs, chunked uploads, notifications, scheduler leases, config key migration, upload verification/retry, and WebDAV HEAD fallback.

Run them with the built image:

```bash
docker run --rm \
  -e ENABLE_BACKUP_SCHEDULER=0 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD:/src" -w /src --entrypoint python \
  vaultwarden-admin:latest -m unittest discover -s tests -v
```

Or in a local Python 3.12 environment:

```bash
pip install -r requirements.txt
ENABLE_BACKUP_SCHEDULER=0 python3 -m unittest discover -s tests -v
```

## API overview

All endpoints live under `BASE_PATH + "/api/"`. Except for login endpoints, they require the session cookie; non-GET requests require `X-VW-Admin: 1`.

- Auth: `POST login`, `POST login/2fa`, `POST logout`, `POST logout-all`, `GET me`
- Audit: `GET audit?q=&limit=&offset=`
- Settings: `GET/POST settings`, `POST settings/reset`, `POST settings/backup`, `POST settings/test-smtp`
- Users / organizations: `GET users`, `POST users/invite`, `POST users/update-revision`, `POST users/org-type`, `POST users/<uuid>/<action>`, `GET orgs`, `POST orgs/<uuid>/delete`
- Diagnostics: `GET diagnostics`, `GET diagnostics/support`, `GET diagnostics/http`
- Backups: `GET/POST backups/destinations`, `GET/POST backups/plans`, `POST backups/run`, `GET backups/runs`, `GET backups/runs/<id>/download`, `POST backups/runs/<id>/restore`, chunked upload `backups/import/chunk/*`, notifications `GET/POST backups/notify`, keys `GET/POST backups/encryption`, and more; see `app.py` and `backup_core/restore.py` for the full route list.

## Known limitations

- Console sign-in supports **TOTP only (`twoFactorProvider=0`)**; accounts with only Passkey / WebAuthn enabled must enable an authenticator in Vaultwarden first.
- Backup and restore target a **SQLite** deployment; `db` / `full` backups do not apply to external MySQL / PostgreSQL.
- The scheduler is designed for a single worker; multi-worker deployments are protected by leases, but keeping `gunicorn -w 1` is recommended.
- Chinese settings labels come from a built-in mapping; new Vaultwarden fields fall back to the official English labels until mapped.
- WebDAV has been verified against several real providers, including compatibility with servers that return `Content-Length: 0` for `HEAD`. The S3 code path has been verified against a local S3-compatible service, but not yet against a real public-cloud S3 account.
- Browser-based restore uploads are subject to reverse-proxy / CDN body limits; for example, Cloudflare's free plan is around 100 MB. Prefer restoring from a local / WebDAV / S3 destination for large archives.
- The one-click restore helper requires host root access and systemd and hard-codes default paths; adjust the scripts and env if your layout differs.
- Only a single allowlisted admin email is supported; multi-admin accounts and fine-grained roles are out of scope.

## License

Licensed under the [GNU Affero General Public License v3.0](LICENSE) (`AGPL-3.0-only`).

Evaluate your deployment environment, key custody, and restore drills before relying on it in production. Vaultwarden itself is licensed under GPL-3.0; this project is an independent console and backup tool and is not affiliated with the Vaultwarden project.