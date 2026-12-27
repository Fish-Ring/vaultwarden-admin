# Vaultwarden Admin

[简体中文](README.md) | **English**

A self-hosted administration console for [Vaultwarden](https://github.com/dani-garcia/vaultwarden). It is served under the same domain at `/vw-admin/`, signs in with a Vaultwarden account, master password, and TOTP, and bridges Vaultwarden's official `/admin` API on the server side. It ships an Ant Design–inspired UI in Simplified Chinese and English, an audit log, and a backup center with optional encryption, scheduling, and offline decryption.

> This project is not affiliated with Vaultwarden or Bitwarden.

## Quick start (recommended)

For a fresh deployment. Requires Linux, Docker with the Compose plugin, Nginx, `openssl`, and `curl`; the optional one-click restore helper also needs `python3` and `systemd`.

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vaultwarden-admin
cd /opt/vaultwarden-admin
sudo bash deploy/install.sh
```

The installer asks for your domain, admin email, and whether to install the restore helper, then automatically:

- generates random `SECRET_KEY`, `ADMIN_TOKEN`, and restore-helper token;
- hashes the admin token into an Argon2id PHC string for `vaultwarden.env` and keeps the original token in the gateway `.env`;
- creates `data/vaultwarden`, `data/gateway`, and `backups` with the right permissions;
- pulls `ghcr.io/fish-ring/vaultwarden-admin:latest` when available, otherwise builds locally;
- starts `vaultwarden` and `vw-admin-gateway` and waits for health checks;
- optionally installs `vw-restore-helper.service` (restricted host-root helper).

Three steps remain after the installer finishes:

1. **Configure Nginx** — use [`deploy/nginx-site.conf.example`](deploy/nginx-site.conf.example), or add `include /opt/vaultwarden-admin/nginx.conf;` to your HTTPS `server { }` that already proxies `/` to `127.0.0.1:8080`, then run `nginx -t && nginx -s reload`.
2. **Register the first account and close signups** — open `https://<your-domain>` and register with the admin email you entered. Then run:

```bash
sed -i 's/^SIGNUPS_ALLOWED=.*/SIGNUPS_ALLOWED=false/' /opt/vaultwarden-admin/vaultwarden.env
cd /opt/vaultwarden-admin && docker compose up -d vaultwarden
```

3. **Sign in to the console** — open `https://<your-domain>/vw-admin/` with that account, master password, and authenticator code.

TOTP (authenticator app) is used when 2FA is enabled on the Vaultwarden account; accounts without 2FA can sign in directly.

> For non-interactive installs, preset `VW_DOMAIN`, `VW_ADMIN_EMAIL`, and `VW_INSTALL_RESTORE_HELPER=0|1`; see `sudo bash deploy/install.sh --help`.

### Files created by the installer

```text
/opt/vaultwarden-admin/
├── docker-compose.yml       Vaultwarden + gateway
├── .env                     gateway config (600)
├── vaultwarden.env          Vaultwarden config (600)
├── restore-helper.env       restore helper config (600, optional)
├── data/vaultwarden/        Vaultwarden data (1000:1000)
├── data/gateway/            gateway data / backup config / restore staging (1000:1000)
└── backups/                 local backup directory (1000:1000)
```

## Existing Vaultwarden: gateway only

For an existing Vaultwarden installation where you only want to add the console. Defaults assume `/opt/vaultwarden` plus `/opt/vw-admin-gateway`; adjust `docker-compose.gateway.yml` and `.env` if your paths differ.

1. In Vaultwarden's `.env`, configure the admin token (Argon2id PHC recommended, **single-quoted** so Compose does not interpolate `$`):

```dotenv
ADMIN_TOKEN='$argon2id$v=19$m=65536,t=3,p=4$...'
ADMIN_RATELIMIT_MAX_BURST=20
ADMIN_RATELIMIT_SECONDS=300
ADMIN_SESSION_LIFETIME=120
```

Keep the original plaintext token for the gateway `.env`. You can generate the hash with `docker run --rm -it vaultwarden/server:1.38.0-alpine /vaultwarden hash`.

2. Clone the repository and configure the gateway:

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vaultwarden-admin
cd /opt/vaultwarden-admin
cp .env.example .env && chmod 600 .env
# Edit .env: SECRET_KEY, original ADMIN_TOKEN, ADMIN_EMAIL, RESTORE_HELPER_TOKEN
# and set HOST_DATA_DIR=/opt/vw-admin-gateway/data
```

3. Prepare directories and permissions:

```bash
mkdir -p /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chown -R 1000:1000 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chmod 700 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
# Make sure /opt/vaultwarden/data and db.sqlite3/-wal/-shm are readable/writable by UID 1000
```

4. Start the gateway and configure Nginx:

```bash
docker compose -f docker-compose.gateway.yml up -d --build
curl -fsS http://127.0.0.1:8090/healthz
```

Add [`nginx.conf`](nginx.conf) to the main HTTPS `server { }`, reload Nginx, and open `/vw-admin/`. For in-console restore, install the helper scripts and systemd unit using the standalone paths noted in [`deploy/restore-helper.env.example`](deploy/restore-helper.env.example).

## Core configuration

Gateway `.env` (normally generated by `deploy/install.sh`):

| Variable | Description |
| --- | --- |
| `SECRET_KEY` | Required; session / signing secret, use a strong random value |
| `ADMIN_TOKEN` | Required; original plaintext Vaultwarden admin token, server-side only |
| `ADMIN_EMAIL` | Required; allowlisted console login email(s), comma-separated for multiple admins. **The first email is the primary admin, the rest are regular admins.** **Empty disables the check — not recommended** |
| `RESTORE_HELPER_TOKEN` | Required; random token shared with the host restore helper |
| `HOST_DATA_DIR` | Host gateway data directory; bundled stack default `/opt/vaultwarden-admin/data/gateway` |
| `VW_INTERNAL_URL` | Gateway-to-Vaultwarden URL, default `http://127.0.0.1:8080` |
| `BASE_PATH` | Console mount path, default `/vw-admin` |
| `COOKIE_SECURE` | Default `1`; set `0` for local HTTP debugging |
| `SESSION_MAX_AGE` | Session lifetime in seconds, default 8 hours |
| `BRAND_NAME` / `BRAND_SHORT` | UI brand name / badge, default `Vaultwarden Admin` / `V` |

Optional backup, upload, scheduler, and timeout variables with defaults are documented in [`.env.example`](.env.example). `vaultwarden.env` uses Vaultwarden's own environment variables (`DOMAIN`, `SIGNUPS_ALLOWED`, `ADMIN_TOKEN`, `SMTP_*`, etc.).

Audit retention can be configured by the primary admin under **Audit Log → Retention settings** in the console (effective immediately, no restart), or through environment defaults: `AUDIT_RETENTION_DAYS` (default 180 days; 0 disables age pruning), `AUDIT_MAX_ROWS` (default 100000; 0 disables the row cap), `AUDIT_EXPORT_BEFORE_PRUNE` (default 1; exports JSONL to `data/audit-exports/` before pruning), and `AUDIT_EXPORT_KEEP_DAYS` (default 30 days). Precedence is **console settings > environment variables > defaults**; **Restore defaults** clears custom values and falls back to environment / defaults. Daily background maintenance also removes expired sessions, login challenges, stale chunk uploads, temporary files older than 24 hours, and expired audit export files; keep the background scheduler enabled.

## Multiple admins and permissions

Multiple admins are configured through `ADMIN_EMAIL` in `.env`; there is no admin table or admin-management UI in the console. **The first email is the primary admin**, and the remaining emails are regular admins. Recreate the gateway container after changing the list.

| Capability | Primary admin | Regular admin |
| --- | --- | --- |
| Sign in; view overview / users / organizations / diagnostics / audit | ✓ | ✓ |
| Routine user operations (invite, resend invite, force sync, reset 2FA, revoke sessions, enable / disable, change organization role) | ✓ | ✓, except targets that are the primary admin |
| System settings, SMTP test, reset configuration | ✓ | ✓ (read-only environment settings hidden) |
| Database backup (official database backup), generate / copy support info | ✓ | ✗ |
| Audit retention settings (retention days, max rows, export before pruning, export retention) | ✓ | ✗ |
| View / manage backup plans, destinations, and notification settings | ✓ | ✗ |
| Manual backup | ✓ | ✗ |
| View backup history | ✓ full details | ✓ read-only summary (time, plan, type, status, file size, succeeded target count) |
| Download / import / restore backups, cancel or delete restore staging | ✓ | ✗ |
| Delete users / delete organizations / delete backup history | ✓ | ✗ |
| Change encryption policy, generate / replace keys, view / export recovery key | ✓ | ✗ |
| Official `/admin/*` compatibility proxy | ✓ | ✗ (`/admin` root still redirects to the console) |

- Every user operation targeting the primary admin account is rejected server-side for regular admins, and those action controls are hidden in the user list.
- Regular admins are rejected server-side from backup configuration, destinations, notifications, encryption, download, restore, and chunked import APIs; backup history omits destination details, error details, checksums, and metadata.
- The users **Account type** filter offers **All / Platform users / Administrators**, and user rows show a **Primary admin** or **Admin** tag.
- The primary admin cannot delete their own account.

## Features

- **Overview**: user counts, enabled/disabled, 2FA count, organization count, versions, and runtime details.
- **Users**: search, status and account-type filters, pagination (default 50; 10 / 25 / 50 / 100 / All), admin tags, invite, force sync, enable/disable, reset 2FA, revoke sessions, resend invite, remove SSO, delete (email confirmation, primary admin only), change organization role (primary admin account protected).
- **Organizations**: list, search, pagination, delete (UUID confirmation).
- **System settings**: dynamically parses the official `/admin` form; save, reload, SMTP test, database backup, reset defaults; secrets are write-only.
- **Diagnostics & support**: version / runtime / browser-side checks and copyable support info.
- **Audit log**: searchable, paginated login / logout / 2FA and write operations; never logs passwords or keys. Keeps 180 days and at most 100000 rows by default, with optional JSONL export before pruning; the primary admin can change retention settings or restore defaults from the page.
- **Backup center**:
  - `db`: consistent SQLite online snapshot; `full`: complete data `tar.gz` (including `db.sqlite3`, `attachments/`, `sends/`, `rsa_key.pem`, `config.json`).
  - Destinations: local directory, WebDAV, S3-compatible storage; connection tests, CRUD, pagination.
  - Schedules: manual / daily / weekly / hourly interval, retention by count and days, SQLite lease and downtime catch-up.
  - Encryption: optional streaming AES-256-GCM (`VWBK2`, compatible with legacy `VWBK1`), exportable recovery key, standalone offline `vw-decrypt`.
  - Upload & restore: verify remote size and retry; 8 MiB chunked uploads by default; staged validation then one-click restore with pre-restore copy and automatic rollback on failure.
  - Notifications: reuses Vaultwarden system SMTP by default or uses a custom SMTP config; multiple recipients are supported (English / Chinese commas, semicolons, or newlines); Webhook plus failure, partial failure, and success notifications with a test action.

## Backup and offline restore

- Backups use **AES-256-GCM** with a 256-bit key derived from the passphrase via `scrypt (N=16384, r=8, p=1)`; new backups use the `VWBK2` 1 MiB streaming format.
- `data/gateway/backup.key` stores the recovery key; `data/gateway/backup-config.key` independently encrypts WebDAV / S3 / notification credentials (`enc:v2:`). **Keep both files when migrating or reinstalling**, and store the exported `vw-backup-recovery-key.txt` offline.
- Offline decrypt / extract works without the console:

```bash
./deploy/vw-decrypt info backup.tar.gz.enc
./deploy/vw-decrypt decrypt backup.tar.gz.enc -o backup.tar.gz --key-file vw-backup-recovery-key.txt
./deploy/vw-decrypt extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt

# Without Docker
pip install cryptography
python3 vw-decrypt.py extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt
```

- In-console restore calls `vw-restore-helper` over a restricted Unix socket (systemd, root), which runs `vw-restore`: validate → save current data copy → stop `vaultwarden` → replace data → start and check `/alive`; roll back automatically on failure. Pre-restore copies live under `/root/backups/vw-restores/`.
- Browser uploads are limited by reverse-proxy / CDN request body limits (Cloudflare free plan is around 100 MB). Prefer server-side local / WebDAV / S3 destinations for large archives.

## Security design

- Admin identity is determined by the `ADMIN_EMAIL` allowlist + Vaultwarden login validation + server-side `ADMIN_TOKEN` bridge, not by "the first user".
- TOTP uses a 5-minute server-side challenge storing only the master password hash, with at most 5 failures; `ADMIN_TOKEN` never reaches the browser.
- Server-side revocable SQLite sessions, sign out of all devices; 20 IP failures in 5 minutes returns 429, with progressive delays on repeated account failures.
- Strict CSP and security headers; write APIs require `X-VW-Admin: 1`; writes under `/admin` validate same-origin `Origin` / `Referer`.
- Non-root `1000:1000` gateway container, read-only root filesystem, `/tmp` tmpfs (`noexec,nosuid`), `cap_drop: ALL`, `no-new-privileges`, pinned image and dependencies, log rotation.
- The restore helper listens only on a local Unix socket, validates the shared token and staged paths, and never exposes the Docker socket to the gateway container.
- Audit logs are pruned deterministically after every write by retention days and a total row cap, and again by daily background maintenance. Before pruning, removed records are appended to `data/audit-exports/audit-YYYYMMDD.jsonl` (UTC date) with mode `0600` by default; export files are kept for 30 days, and if the export fails the original logs are left untouched. Expired sessions, rate-limit records, login challenges, stale chunk uploads, and temporary files older than 24 hours are cleaned by periodic maintenance; container stdout logs rotate via Docker `json-file` (10MB × 3).

## Tests

```bash
docker build -t vaultwarden-admin:test .
docker run --rm \
  -e ENABLE_BACKUP_SCHEDULER=0 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD:/src" -w /src --entrypoint python \
  vaultwarden-admin:test -m unittest discover -s tests -v
```

60 `unittest` tests cover encryption/decryption, archive safety, offline decryption, sessions and rate limiting, multi-admin roles and permissions, sensitive config isolation, sanitized backup history, multiple notification recipients, audit retention/export, console retention settings validation, daily maintenance, stale upload/temp cleanup, restore state reconciliation, 2FA challenges, scheduled backup history, chunked uploads, notifications and system SMTP reuse, scheduler leases, config key migration, upload verification/retry, and WebDAV identity size checks plus PROPFIND fallback.

## API overview

Endpoints live under `BASE_PATH + "/api/"` and require the session cookie except login endpoints; non-GET requests require `X-VW-Admin: 1`. Main groups: auth (`login`, `login/2fa`, `logout`, `logout-all`, `me`), audit, settings (including reset / backup / SMTP test), users and organizations, diagnostics, and backups (destinations, plans, runs, download, restore, chunked import, notifications, encryption keys). Regular admins can only access the sanitized `GET backups/runs` history; other backup and sensitive configuration endpoints are primary-admin only. See `app.py` and `backup_core/restore.py` for the full route list.

## Known limitations

- Console sign-in supports **TOTP (`twoFactorProvider=0`) only**; accounts with only Passkey / WebAuthn enabled must enable an authenticator in Vaultwarden first.
- Backup / restore targets **SQLite**; `db` / `full` backups do not apply to external MySQL / PostgreSQL.
- Keep `gunicorn -w 1`; multi-worker deployments have SQLite lease protection, but single-worker is the intended default.
- Chinese settings labels come from a built-in mapping; new Vaultwarden fields fall back to official English labels until mapped.
- WebDAV has been verified against several real providers (including `HEAD` returning `Content-Length: 0` and Apache compressed responses without a length; it uses `Accept-Encoding: identity` and a `PROPFIND getcontentlength` fallback); the S3 code path has been verified against a local S3-compatible service, but not yet against a real public-cloud S3 account.
- One-click restore requires host root and systemd; without the helper, the console, backups, downloads, and offline decryption still work.
- Admin roles are determined solely by the order of `ADMIN_EMAIL` in `.env`; the console does not manage admins.

## License

Licensed under the [GNU Affero General Public License v3.0](LICENSE) (`AGPL-3.0-only`). Vaultwarden itself is licensed under GPL-3.0; this project is an independent console and backup tool and is not affiliated with the Vaultwarden project.