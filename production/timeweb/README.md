# Timeweb production frontend

`site/` is the verified public frontend currently served by **nabex-site-new**, server 9769983, from `/var/www/nabex-site`. `manifest.json` records its exact bytes and the protected payment file checksum. It preserves the light theme, mobile and Workspace loader fixes, all 15 preview elements and their local H.264 assets, 26 blog articles, and the contact address `sport022002@gmail.com`.

The repository's `web_workspace_frontend/` contains further development that differs from production, including model flags and studio modules. It is not an interchangeable production release. Do not copy that directory wholesale to Timeweb. This snapshot deliberately preserves both versions without rolling back ongoing development.

## Verified backup

The full site, including inactive files and payment JavaScript, is backed up on the existing server at `/root/nabex-site-sync-h1_lf99o/site.tar.gz`. Its byte size and SHA-256 are in `manifest.json`. Every regular file was read back from the archive and compared with the live file; there were no symlinks. A copy of `/etc/nginx/sites-available/default` is stored beside the archive. Backups and server configuration stay private on the server and are not served by the website.

Only public files whose HTTP bytes matched the server's inventory are in Git. The inactive physical `ai-video-generator.html` redirects to `/ai-video-generator/`; the canonical directory page is preserved. Old `.backup` files and operational artifacts are excluded. No credentials, application database, uploaded user media, or private configuration are part of this public snapshot. This is a frontend backup, not a database backup.

## Publishing and verification

On an isolated checkout of a reviewed revision:

```sh
python3 scripts/timeweb_site_release.py --check-source
python3 scripts/check_timeweb_site.py
```

On **nabex-site-new**, using that same checkout:

```sh
python3 scripts/timeweb_site_release.py
# Review the preflight, then apply only if this release is intended:
python3 scripts/timeweb_site_release.py --apply
```

The command defaults to read-only validation. It never copies `nabex-payments.js` or changes Nginx, billing, model backend configuration, credentials, or database data. It rejects a different payment checksum, unexpected destination files, unsafe paths, and symbolic links. It preserves unrelated files. Changed files are backed up before atomic replacement; failed writes are rolled back without overwriting concurrent edits.

For a future release, intentionally update `site/` and its manifest hashes/sizes. For changed existing files, record the current production hash as `previous_sha256`. Run checks and browser acceptance before publishing. A stale or modified source directory fails validation. Do not enable automatic deployment merely because this snapshot is merged.

The existing Nginx blog HTML revalidation rule (`NABEX_BLOG_HTML_REVALIDATE_V1`) remains on the server. Existing TLS and proxy configuration are preserved. Restoring a full server archive requires reviewing the saved Nginx configuration and running `nginx -t`; this publication command does not apply server configuration.

After any release, verify desktop and mobile: homepage → tariffs, homepage → blog → article, reload/theme persistence, Workspace opening, contact links, and all 15 previews. Query versions currently present in HTML must remain matched to their assets. Use public HTTP hashes to distinguish a stale browser cache from a file deployment problem.
