# Security Policy

## Reporting a vulnerability

Please report security issues **privately** using GitHub's
[Security Advisories](https://github.com/Fish-Ring/vaultwarden-admin/security/advisories/new)
for this repository. Do not open a public issue containing exploit details,
credentials, tokens, backup keys, or server addresses.

Please include:

- affected version / commit,
- a clear description of the impact,
- minimal reproduction steps,
- any suggested fix or mitigation.

## Scope and deployment notes

This project is an administration gateway for Vaultwarden. It stores credentials
and backup encryption keys, so deployment mistakes can be serious:

- Keep `.env`, `data/`, `backup.key`, `backup-config.key`,
  `restore-helper.env`, and `vw-backup-recovery-key.txt` out of version control
  and restrict their filesystem permissions.
- Set a real `ADMIN_EMAIL` allowlist. Leaving it empty disables the allowlist.
- Use strong random values for `SECRET_KEY` and `RESTORE_HELPER_TOKEN`.
- Terminate HTTPS in front of the gateway and keep `COOKIE_SECURE=1`.
- The restore helper runs as root on the host by design; only expose its Unix
  socket through the gateway data directory and never publish the socket or
  Docker socket to untrusted containers.
- Store encrypted backup recovery keys offline and separately from the backups.
- Report issues in Vaultwarden itself to the
  [Vaultwarden project](https://github.com/dani-garcia/vaultwarden/security).