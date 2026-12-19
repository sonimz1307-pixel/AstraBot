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
The adapter is isolated in `kling45_kie.py`; `kling45_runner.py` creates a task once, persists the returned taskId through a callback before polling, resumes only by a known taskId, and uses bounded backoff. It does not activate generation, change existing tariffs, or submit provider requests during tests. A provisional retail pricing helper is isolated in `kling45_pricing.py`: 1 token/sec at 480p and 4 tokens/sec at 1080p. These are planning values only, not an approved customer tariff. The helper is not yet wired into customer billing or displayed in the UI; verify the live KIE account price and calculate margin before enabling paid traffic. No paid generation, top-up, Supabase change, production deployment, or secrets change is part of this work.

Before enabling customer surfaces, finish:
1. Add the model to authenticated Workspace API validation and server-side billing only after the Kling 4.5 charge/refund RPC allowlists have been explicitly migrated and staging-verified.
2. Add durable taskId persistence/recovery and confirmed idempotent refund behavior.
3. Add Workspace and Telegram UI/menu parity and tariff display.
4. Add mock integration tests for provider task lifecycle and reliable queue recovery, including the ambiguous createTask response case.
5. KIE documents `callBackUrl` and HMAC verification using `KIE_WEBHOOK_HMAC_KEY`, `X-Webhook-Timestamp` and `X-Webhook-Signature`. The signature verifier is isolated in `kling45_webhook.py` with unit tests, but no callback route is wired yet. Keep polling until the callback route, authoritative status lookup, idempotent completion handling and the secret are configured.
6. Add the separate 480p draft-to-1080p promotion flow only after explicit tariff approval; every promotion is a separately billed KIE task and the draft expires for promotion after 14 days.
7. Keep generation feature-flagged off until tariff and staging checks pass.

Official KIE docs:
- https://docs.kie.ai/market/kling/v4-5-preview-text-to-video
- https://docs.kie.ai/market/kling/v4-5-preview-image-to-video
