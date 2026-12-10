# Premium header release gates

Scope: index.html and three premium assets only. Preserve existing app.js,
styles.css, payment scripts, tariffs, V3 localization and other pages.

## Before approval
- Require successful overlay and browser CI for the exact reviewed commit.
- Capture a fresh local production snapshot. Do not rely on the older preview.
- Build a new isolated preview using build_premium_header_preview.py.
- Compare all non-release files byte for byte against the snapshot.
- Record SHA-256 for the original index, proposed index and three assets.
- Verify V3 selector integration, both themes, mobile layout and Workspace
  navigation against the isolated preview, without paid generation or payment calls.
- Stop if an existing premium asset differs, markup is ambiguous, or any test fails.

## Publication (separate owner approval required)
- Recheck current production index digest against the reviewed snapshot.
- Verify all target paths are regular files or absent; reject symlinks.
- Create a new private backup of the original index and any existing premium assets,
  recording absent assets and original permissions.
- Verify backup digests and record the precise release manifest.
- Install new assets before replacing index.html. Use same-filesystem temporary
  files and atomic replacement for index.html. Never replace app.js or styles.css.
- Check HTTP status, asset delivery and UI behavior. No paid actions.
- Do not merge main, restart Nginx or alter backend configuration.

## Rollback
- If publication fails, stop and compare current digests against the release manifest.
- Restore original assets if present, restore the original index atomically, and
  remove newly introduced assets only after restoring the old index.
- Never overwrite a concurrent modification. Stop for manual review on mismatch.
- Verify restored digests and public HTTP response.

This document is a release contract, not an executable publisher.
No production action is authorized by committing this file.
