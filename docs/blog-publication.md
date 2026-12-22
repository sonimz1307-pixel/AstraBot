# Published NABEX blog sources

The blog was served from Timeweb but absent from this repository. This change preserves the public production files fetched on 2026-12-22, including all 26 articles, the index, shared CSS, two covers and the existing browser calculator. No article text, styling, prices, payment code or live server files were changed.

The raw SHA-256 and size of each file are recorded in `blog-source-manifest.json`. Blog files are marked `-text` in `.gitattributes` so Git's Windows newline conversion cannot silently invalidate this baseline. Existing trailing spaces are retained in the snapshot; only blank-at-end-of-line warnings are disabled for this preserved directory. The sitemap and robots files in `docs/` are reference copies for the audit, not deployment replacements for the site's root files.

Run from the repository root:

```sh
python scripts/check_blog_snapshot.py
```

This verifies file completeness and hashes, article count, title uniqueness, one H1 per page, descriptions, canonical URLs, JSON-LD syntax, sitemap membership, blog links, anchors and local assets. A path-scoped GitHub Actions workflow runs the same checks without a database, API key, payment or generation request.

## Live validation

- Index and 26 articles: HTTP 200; 26 unique titles; every page has its expected canonical and one H1.
- Sitemap: 41 unique URLs including the index and every article.
- All remaining 13 internal destination paths returned HTTP 200, including the AI landing pages, tariffs and legal pages.
- All local CSS, JavaScript and image assets were fetched successfully.
- The browser showed 26 articles on desktop and 390px mobile width. No horizontal page overflow was observed on the blog index. This is a viewport check, not a physical-device test.
- HappyWan and Nano Banana article layouts were checked at mobile width: no horizontal page overflow or failed cover images was observed. The calculator responded to model, duration and token-pack changes; for Veo sound at 8 seconds it displayed 24 tokens and changed the illustrative amount from 312 to 216 rubles between the 5-token and 200-token packages. This checks arithmetic and UI, not current commercial pricing or payment processing.
- A search crawler returned an older index with 24 articles. The fresh HTTPS response and browser show 26. Do not republish old content merely to match the crawler's cached page.

## Publication boundaries

This commit is a source reconciliation, not a production deployment. Preserve the currently published Timeweb files. Do not upload the repository's whole `web_workspace_frontend` folder: the live homepage, app loader, theme and T-Bank payment files have independent production changes.

For a future blog-only release:

1. Review the article changes and update the manifest deliberately, preserving provenance for new or modified content.
2. Run the source check and browser checks for the affected article layouts and calculator.
3. Back up `/var/www/nabex-site/blog` and compare live file hashes with the expected baseline before writing.
4. Publish only the reviewed blog files. Leave root `index.html`, `app.js`, `nabex-payments.js`, Nginx, the database and workers untouched.
5. If article URLs change, update and review the live sitemap separately; the `docs/` reference copy is not an automatic deployment input.
6. Verify public pages and assets, retaining a rollback copy.

Remaining editorial work should be a separate change: review content relevance, actual model availability and conversion into the relevant studio. For example, the HappyWan launch article says the model is available, while the older comparison article describes it as a blocked preview. Confirm the current product state before reconciling those statements. The blog's global theme integration also needs a separate reviewed implementation; this preservation commit does not claim to fix it.
