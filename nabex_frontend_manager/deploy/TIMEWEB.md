# Timeweb staging deployment checklist

Do not execute initial installation until the owner approves it. No production publish in this release.

1. Review the exact release commit, dependency lock, CI and security findings. Verify the archive checksum through an independent trusted channel.
2. Create dedicated system identity nabex-frontend with no interactive login and no sudo. Confirm it has no other group memberships or write access to production.
3. Install reviewed code and virtual environment under /opt/nabex-frontend-manager, owned by root, not writable by the runtime user.
4. Create /srv/nabex-frontend-manager/staging as a private directory owned by the service account. Copy only the four reviewed regular files from the existing preview, not symlinks or arbitrary directories. Never expose this directory via the production web server.
5. Configure /etc/nabex-frontend-manager/config.env (root-owned mode 0600) with issuer, exact resource URL, organization and explicit authorized subjects. Do not copy any existing analytics credentials.
6. Review and verify the provided systemd unit before installing; start locally only. Confirm unauthenticated MCP calls are rejected and production access is blocked.
7. Verify real WorkOS access token format, signing key discovery, audience, organization, subjects, OAuth client ID and effective scopes using the dedicated Frontend Manager application. No tokens in logs or chat.
8. Only after explicit separate approval: configure dedicated DNS and TLS virtual host, validate nginx -t, then reload. Do not change existing routes. Verify Host and Origin rejection and protected-resource discovery externally.
9. Connect the approved ChatGPT client, test read-only first, then test scoped staging edits on a disposable file and restore it.
10. Stop and disable the service if verification fails. Remove only the new proxy configuration after nginx -t. Do not modify the live website during rollback.

## Updating an already-installed staging manager

Run the guarded updater as root from the Timeweb console. The updater preserves the existing explicit WorkOS subject allowlist; do not paste user IDs or secrets into the command.

```bash
set -Eeuo pipefail
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
curl -fsSL \
  'https://raw.githubusercontent.com/sonimz1307-pixel/AstraBot/1ae777d400a956c1c9823315d90739073de144b7/nabex_frontend_manager/deploy/update-local.sh' \
  -o "$tmp"
bash "$tmp" --approved-local-update
```

The updater downloads only the three reviewed Python modules from pinned commit `ffea86929fdef045a190794b578cd0642144dac7`, backs up the current modules and config, and verifies the WorkOS staging authorization-server metadata before changing anything. It checks the exact issuer, JWKS URL, PKCE S256, authorization-code and refresh-token grants, and public-client token authentication. It then pins the manager's exact OAuth client ID while preserving the existing resource URL, organization, subject allowlist and unrelated settings.

After restart it waits for local readiness and verifies:
- the protected-resource metadata advertises the exact WorkOS issuer and expected resource;
- both `frontend:read` and `frontend:write` scopes are advertised;
- unauthenticated MCP requests still receive HTTP 401.

If an update or post-update check fails, the updater restores the previous modules and config and restarts the previous service. It does not modify production files, Nginx routes, Render services, or the live site's content.

## Remaining verification

- Complete the real ChatGPT OAuth login with the exact allowlisted AuthKit subject.
- Confirm ChatGPT exposes the four Frontend Manager tools.
- Test read-only listing/preview first, then a disposable staging write with `frontend:write` and restore the test file.
- Production publication remains disabled and requires a separate explicit approval.
