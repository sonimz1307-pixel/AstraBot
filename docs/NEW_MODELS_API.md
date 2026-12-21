# NABEX Workspace API — new model integration

This is an internal integration contract for the existing authenticated Workspace API.
It does not introduce a new public developer-key API and does not authorize production rollout.

## Authentication

All generation requests in this document use the existing Workspace session:
- `Authorization: Bearer <workspace access token>`, or the existing HttpOnly Workspace session cookie.
- Protected generation handlers use `get_current_workspace_user`; current legal-consent checks remain in force.
- The authenticated account identity is taken from the verified session, never from a caller-supplied user ID.

## Generation routes

| Capability | Method and route | Provider/model selector |
|---|---|---|
| Image generation | `POST /api/workspace/image/run` | `nano_banana_3`, `gpt_image_26` |
| Image tariffs | `GET /api/workspace/image/nano-banana-3/tariffs` | Nano Banana 3 |
| Image tariffs | `GET /api/workspace/image/gpt-image-26/tariffs` | GPT Image 2.6 |
| Video generation | `POST /api/workspace/video/run` | `seedance25`, `happywan`, `wan3`, and supported Kling provider models |
| Video job status | `GET /api/workspace/video/job/{job_id}` | Existing Workspace job lifecycle |
| Music generation | `POST /api/workspace/music/run` | `backend=sunoapi` |
| Music task status | `GET /api/workspace/music/task-status` | SunoAPI task lookup |

## Required behavior

1. Validate provider, model, mode, duration, resolution, references and prompt before charging.
2. Use server-side tariff calculation; never trust a client-supplied token cost.
3. Use a stable client request identity for retryable submissions where supported.
4. Persist queue/job identity and provider task ID before treating submission as accepted.
5. Distinguish terminal provider failure from timeout/unknown submission. Unknown outcomes remain retryable/reconcilable and must not trigger an automatic refund or a second provider POST.
6. Refund only the exact original debit and confirm the resulting ledger entry.
7. Keep model availability behind the existing feature flags and provider/queue readiness guards.

## Kling 3.0 KIE route status

The separate legacy `/api/kling3-kie/create` route is not included as a supported public integration contract yet. Its billing path must be brought onto the same verified idempotent charge/refund and task-recovery contract before third-party use. Do not expose provider credentials or bypass Workspace authentication.

## Release boundary

This document describes code-level routes only. It does not claim that provider credentials, external provider calls, live callbacks, staging runtime, or production generation have been tested. No database migration, Supabase change, production deployment, or paid generation is part of this contract.
