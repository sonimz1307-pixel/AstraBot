# Timeweb staging deployment checklist

Do not execute initial installation until the owner approves it. No production publish in this release.

1. Review the exact release commit, dependency lock, CI and security findings. Verify the archive checksum through an independent trusted channel.
2. Create dedicated system identity nabex-frontend with no interactive login and no sudo. Confirm it has no other group memberships or write access to production.
3. Install reviewed code and virtual environment under /opt/nabex-frontend-manager, owned by root, not writable by the runtime user.
4. Create /srv/nabex-frontend-manager/staging as a private directory owned by the service account. Copy only the four reviewed regular files from the existing preview, not symlinks or arbitrary directories. Never expose this directory via the production web server.
5. Configure /etc/nabex-frontend-manager/config.env (root-owned mode 0600) with issuer, exact resource URL, organization and explicit authorized subjects. Do not copy any existing analytics credentials.
6. Review and verify the provided systemd unit before installing; start locally only. Confirm unauthenticated MCP calls are rejected and production access is blocked.
7. Verify real WorkOS access token format, signing key discovery, audience, organization, subjects and effective scopes using a dedicated test application. No tokens in logs or chat.
8. Only after explicit separate approval: configure dedicated DNS and TLS virtual host, validate nginx -t, then reload. Do not change existing routes. Verify Host and Origin rejection and protected-resource discovery externally.
9. Connect the approved ChatGPT client, test read-only first, then test scoped staging edits on a disposable file and restore it.
10. Stop and disable the service if verification fails. Remove only the new proxy configuration after nginx -t. Do not modify the live website during rollback.

## Updating an already-installed staging manager

After confirming the one authorized WorkOS AuthKit user ID (the sub claim), run the guarded updater as root from the Timeweb console:

```bash
bash update-local.sh --approved-local-update user_<verified-id>
```

The updater downloads only the three reviewed Python modules from pinned commit `dfeeb0a94a308e70763d20ae45ff91cba1c1c2ac`, backs up the current modules and config, canonicalizes the staging issuer, replaces only `NABEX_FRONTEND_SUBJECTS`, restarts the manager, and verifies:
- the resource URL and canonical WorkOS issuer in protected-resource metadata;
- both `frontend:read` and optional `frontend:write` scopes are advertised;
- unauthenticated MCP requests still receive HTTP 401.

If any post-update check fails, the updater restores the prior modules and config and restarts the prior service. It does not modify production files, Nginx routes, Render services, or the live site's content.

## Remaining verification

- Complete the real ChatGPT OAuth login with the exact allowlisted AuthKit subject.
- Confirm ChatGPT exposes the four Frontend Manager tools.
- Test read-only listing/preview and a disposable staging write with `frontend:write`.
- Production publication remains disabled and requires a separate explicit approval.
