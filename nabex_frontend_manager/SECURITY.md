# NABEX Frontend Manager — security contract

Status: design only; not deployed. This component is separate from analytics MCP.
Production root: /var/www/nabex-site (not writable by MCP runtime).
Staging root: dedicated non-root-owned directory; never /root.
Initial allowlist: index.html, premium-header.css, premium-header.js, premium-theme.css.
Existing app.js, styles.css, language V3, payment and admin files excluded from writes.
Operations: list allowed files, read file, stage replacement with expected SHA-256,
validate staged files, show diff. No generic shell, arbitrary paths, URLs or uploads.
Reject symlinks, traversal, unexpected filenames and oversized files. Use atomic
replacement and a dedicated OS identity; no sudo. Do not mount production secrets.
Remote transport: MCP Streamable HTTP over HTTPS with OAuth access token validation
(issuer, audience, expiry, explicit scopes). Fail closed; validate Origin where present.
Never log credentials or file contents. Audit operation, actor, filename and hashes.
Production publication and rollback are separate privileged operations, disabled
in initial release. Require explicit human approval bound to the exact reviewed
manifest; backup and verify hashes before any publication. No auto-deploy.
Tests: authorization, scope separation, traversal, symlinks, size limits, stale
hash, concurrent edits, atomicity, production isolation, OAuth and MCP protocol.
Do not install or expose an endpoint until tests pass and hosting approval is given.
