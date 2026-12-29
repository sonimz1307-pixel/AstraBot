# AstraBot

## Timeweb production website

The verified, deployed NABEX frontend is preserved in [`production/timeweb/site`](production/timeweb/site), with its manifest, backup record and publication instructions in [`production/timeweb/README.md`](production/timeweb/README.md).

Use `scripts/timeweb_site_release.py` for a guarded Timeweb preflight/publication. `web_workspace_frontend/` is the development tree and differs from the live release; copying it directly to production can lose theme, preview, contact and loading fixes. The release command never writes the payment module. Existing staging deployment remains separate.
