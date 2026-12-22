# NABEX blog: preserved sources and shared appearance

The blog was served from Timeweb but absent from this repository. This change preserves the public production files fetched on 2026-12-22, including all 26 articles, the index, shared CSS, two covers and the existing browser calculator. The original unmodified capture is retained in commit `663f665`. This revision adds shared appearance controls to all 27 pages and clarifies HappyWan Preview status, confirmed in the public production app.js. Tariff numbers and payment code are unchanged.

The current SHA-256 and size of each file are recorded in `blog-source-manifest.json`; `captured_sha256` retains the original public bytes for revised files. New authored theme assets are marked separately. Blog files are marked `-text` in `.gitattributes` so Git's Windows newline conversion cannot silently invalidate this baseline. Existing trailing spaces are retained in the snapshot; only blank-at-end-of-line warnings are disabled for this preserved directory. The sitemap and robots files in `docs/` are reference copies for the audit, not deployment replacements for the site's root files.

Run from the repository root:

```sh
python scripts/check_blog_snapshot.py
```

This verifies file completeness and hashes, article count, title uniqueness, one H1 per page, descriptions, canonical URLs, JSON-LD syntax, sitemap membership, blog links, anchors and local assets. A path-scoped GitHub Actions workflow runs the same checks without a database, API key, payment or generation request.

## Validation

- Index and 26 articles: HTTP 200; 26 unique titles; every page has its expected canonical and one H1.
- Sitemap: 41 unique URLs including the index and every article.
- All remaining 13 internal destination paths returned HTTP 200, including the AI landing pages, tariffs and legal pages.
- All local CSS, JavaScript and image assets were fetched successfully.
- The browser showed 26 articles on desktop and 390px mobile width. No horizontal page overflow was observed on the blog index. This is a viewport check, not a physical-device test.
- HappyWan and Nano Banana article layouts were checked at mobile width: no horizontal page overflow or failed cover images was observed. The calculator responded to model, duration and token-pack changes; for Veo sound at 8 seconds it displayed 24 tokens and changed the illustrative amount from 312 to 216 rubles between the 5-token and 200-token packages. This checks arithmetic and UI, not current commercial pricing or payment processing.
- A search crawler returned an older index with 24 articles. The fresh HTTPS response and browser show 26. Do not republish old content merely to match the crawler's cached page.

## Publication boundaries

The baseline is a source reconciliation. The theme revision is published separately using `scripts/publish_blog_release.py`, pinned to a full reviewed commit. Its default mode is read-only preflight; `--apply` checks live baseline hashes, backs up changed blog files, writes shared assets before HTML, and verifies that nabex-payments.js is unchanged. It rolls back its own writes on failure. A single size-bounded GitHub archive avoids repeated HTTPS requests; only regular, named blog members are read into memory, and no archive files are extracted to the filesystem. Do not upload the repository's whole `web_workspace_frontend` folder: the live homepage, app loader, theme and T-Bank payment files have independent production changes.

For a future blog-only release:

1. Review the article changes and update the manifest deliberately, preserving provenance for new or modified content.
2. Run the source check and browser checks for the affected article layouts and calculator.
3. Back up `/var/www/nabex-site/blog` and compare live file hashes with the expected baseline before writing.
4. Publish only the reviewed blog files. Leave root `index.html`, `app.js`, `nabex-payments.js`, Nginx, the database and workers untouched.
5. If article URLs change, update and review the live sitemap separately; the `docs/` reference copy is not an automatic deployment input.
6. Verify public pages and assets, retaining a rollback copy.

## Shared theme and availability revision

- All 27 pages read `nabex:interfaceTheme` before styles load; the fallback is dark, matching the main header.
- A labelled keyboard-accessible button changes the same preference. Reload, navigation, pageshow and cross-tab storage changes are supported.
- The light palette covers common article layouts, the custom HappyWan layout, quotes, related links, tables and calculator controls. Dark styling is retained.
- Local browser validation covered every article at 390×844 in light mode: the saved theme, one toggle and no horizontal page overflow. HappyWan reload and both themes were checked separately. The calculator at 320px still returned 24 tokens / 216 rubles for the existing Veo sound 8-second example; horizontal scrolling remains inside its table.
- Public app.js was fetched on 2026-12-22 and contained `HAPPYWAN_PREVIEW = true`. The HappyWan article and blog cards now state that paid website generations are disabled in Preview. Telegram availability is deferred to the actual bot menu, not asserted from the website flag.

No database, workers, model switches, tariffs or payment logic are changed by this revision.

Publisher tests cover dry runs, normal and repeated publication, live-edit conflicts and rollback after an injected write failure. All four passed locally without network calls, and run in the blog workflow.
