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

## Safety and rollout
The adapter is isolated in `kling45_kie.py` and does not activate generation, change existing tariffs, or submit provider requests during tests. No token tariff is assigned until the current KIE credit rate, USD/RUB conversion, and NABEX margin are verified. No paid generation, top-up, Supabase change, production deployment, or secrets change is part of this work.

Before enabling customer surfaces, finish:
1. Add the model to authenticated Workspace API validation and server-side billing.
2. Add durable taskId persistence/recovery and confirmed idempotent refund behavior.
3. Add Workspace and Telegram UI/menu parity and tariff display.
4. Add mock integration tests for provider task lifecycle and queue recovery.
5. Keep generation feature-flagged off until tariff and staging checks pass.

Official KIE docs:
- https://docs.kie.ai/market/kling/v4-5-preview-text-to-video
- https://docs.kie.ai/market/kling/v4-5-preview-image-to-video
