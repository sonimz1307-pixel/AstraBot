# Kling 4.5 Preview — KIE integration contract

## Provider identifiers
- Text-to-Video: `kling-4.5-preview/text-to-video`
- Image-to-Video: `kling-4.5-preview/image-to-video`
- Unified task submission: `POST /api/v1/jobs/createTask`
- Unified task status: `GET /api/v1/jobs/recordInfo?taskId=...`

## Verified input contract
- Prompt is required.
- Duration is an integer from 3 to 45 seconds.
- Resolution is `480p` or `1080p`.
- Text-to-Video accepts `aspect_ratio`: `auto`, `21:9`, `16:9`, `4:3`, `1:1`, `3:4`, `9:16`.
- Image-to-Video requires `first_frame_url`; optional `last_frame_url` requires the first frame.
- Audio is generated together with the video; there is no audio-off parameter.
- A 480p draft and its 1080p draft-to-video conversion are separately billable. Draft promotion is intentionally not implemented in this first adapter slice.

## Retail tariff economics (reference only; no live account verification)

The current NABEX face value is 9 RUB per retail token (same convention as the existing Kling 3.0 - New tariff). The proposed Kling 4.5 retail rates are 1 NABEX token/sec at 480p and 4 NABEX tokens/sec at 1080p.

At the Bank of Russia reference rate for 2026-12-19 (83.4458 RUB/USD), Kie.ai's currently published promotional prices ($0.044/sec at 480p and $0.177/sec at 1080p) imply direct provider costs of approximately 3.67 RUB/sec and 14.77 RUB/sec. Gross margin against 9 RUB/token is approximately 59.2% and 59.0%.

For a conservative non-promotional comparison, Kling's own published prices are $0.049/sec and $0.197/sec. At the same reference FX rate, these imply costs of approximately 4.09 RUB/sec and 16.44 RUB/sec, leaving gross margins of approximately 54.6% and 54.3%.

These are reference calculations, not a live KIE account quote. They exclude FX spread, payment/top-up fees, VAT/tax, infrastructure and storage. Recheck the effective credit acquisition cost and current provider tariff before enabling paid traffic. The 480p draft-to-1080p conversion is a separate paid task and must be charged separately if added later.

## Database billing prerequisite

`kling45_billing.py` calls the shared `nabex_wan3_charge_once` RPC with the new `kling45_video` reason. The checked-in `docs/NANO_BANANA_3_CHARGE_CANDIDATE.sql` currently allowlists only `wan3_video`, `seedance25_video` and `nano_banana_3`; therefore the Kling 4.5 reason is not supported by that candidate. The generic atomic refund candidate also lacks `kling45_video_refund` and its source mapping. This PR adds two separate, manual-only proposals: `docs/KLING45_CHARGE_ALLOWLIST_CANDIDATE.sql` and `docs/KLING45_REFUND_ALLOWLIST_CANDIDATE.sql`, plus the application-level source/refund mapping. These files are not migrations and have not been applied. Supabase remains untouched. Before any customer activation, review both candidates against the exact live RPC definitions and grants, obtain explicit database-change approval, then verify an isolated staging debit, taskId persistence and idempotent refund. Until all of that is complete, the billing path is not production-ready and the feature must remain disabled.

## Safety and rollout

The adapter is isolated in `kling45_kie.py`; `kling45_runner.py` creates a task once, persists the returned taskId through a callback before polling, resumes only by a known taskId, and uses bounded backoff. The Telegram worker uses a dedicated reliable Redis queue, verifies the queue is isolated from other model queues, persists taskId in the exact verified charge row, renews its lease, and does not refund ambiguous provider outcomes. These are code-level contracts covered by offline tests; they are not evidence of a live provider or staging run.

The provisional pricing helper is wired into the locked Workspace preview: 480p — 1 token/sec, 1080p — 4 tokens/sec, duration 3–45 sec. This is a planning tariff, not an approved customer tariff. The current Workspace UI shows a Preview model and the API rejects Kling 4.5 before any charge because `KLING45_WORKSPACE_GENERATION_ENABLED = False`. The gated Telegram first slice is deliberately limited to the documented default 1080p/5 sec (20 tokens); its entry message states that explicitly. A user-facing duration/resolution settings menu is deferred to a separate release and must be completed before offering configurable Telegram modes.

The Telegram charge and refund functions depend on allowlist extensions to shared database RPCs. The two `*_ALLOWLIST_CANDIDATE.sql` files are review-only proposals, not migrations. No Supabase RPC or schema has been changed. The worker is disabled unless `KLING45_WORKER_ENABLED=1`. Telegram generation now requires two independent opt-ins: `KLING45_TG_ENABLED=1` and `KLING45_TG_BILLING_READY=1`; either missing flag keeps the feature closed before charging or queue submission. Keep both off until the database candidates are reviewed, explicitly approved, applied only to isolated staging, and verified there.

The KIE webhook signature verifier is isolated and unit-tested, but no callback route is wired; polling remains the recovery mechanism. No live KIE account quote, live provider generation, paid traffic, production deployment, secret change, or database migration is confirmed by this PR.

## Remaining release gates

1. The current PR head has passing offline CI, including disposable PostgreSQL charge/refund candidate regressions, Telegram worker contracts, Workspace lockout, and mobile/browser preflight. These are isolated tests, not live service validation.
2. The charge/refund SQL remains review-only. Compare its baseline guards, function owner, SECURITY DEFINER settings, search_path and effective grants against the intended isolated staging RPC definitions before any application. This repository task does not authorize or perform Supabase changes.
3. Telegram is limited to the documented default 1080p/5 sec (20 tokens); user-facing duration/resolution controls remain deferred.
4. Run an isolated staging debit, reliable-queue enqueue, taskId persistence, worker restart/resume, terminal failure and idempotent refund test using a fake provider or an explicitly approved non-billable test path. This requires an explicitly authorized staging database change; Production remains out of scope.
5. Verify the current KIE account price and all-in cost before approving the retail tariff; reference FX estimates are not a live quote.
6. The webhook verifier is implemented but no callback route is wired; polling is the current recovery path. Decide separately whether a callback route and 480p draft-to-1080p promotion are needed.
7. Keep Workspace API, Telegram and worker generation flags off until all relevant gates pass and the required staging verification is explicitly authorized.

Official KIE docs:
- https://docs.kie.ai/market/kling/v4-5-preview-text-to-video
- https://docs.kie.ai/market/kling/v4-5-preview-image-to-video
