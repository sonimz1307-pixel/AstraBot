# NABEX model integration policy

Every new image/video model is a two-surface release. A provider is not considered integrated until it is available in both the NABEX website and the Telegram bot.

## Required work for every new model

1. Website: model registry, settings, server-side tariff quote, submission route, status/result handling.
2. Telegram: visible menu entry, text-to-image and/or image-to-image mode, reference limits, tariff display, and clear disabled-state messaging.
3. Worker: a dedicated or shared reliable queue consumer, provider task-ID persistence, retry/recovery, result delivery to Telegram, and terminal-failure settlement.
4. Billing: one canonical tariff source, idempotent debit, verified refund only for confirmed failures, and no refund for ambiguous provider submissions.
5. Tests: mocked adapter tests, queue recovery tests, billing/refund tests, frontend tests, and a model-surface parity test.
6. Release gates: feature flags remain off until the API and worker are deployed compatibly. Never run paid smoke generations without separate explicit approval.

## CI enforcement

Add every newly released model to model_surface_contract.py in the same commit. tests/test_model_surface_parity.py checks that the website route and frontend, Telegram menu and modes, worker processor, reliable queue, and billing settlement are all present. A model missing either customer surface fails CI.

## Current new-model contract

- GPT Image 2.6: website + Telegram, with Telegram activation behind NABEX_GPT_IMAGE_26_TELEGRAM_ENABLED.
- Nano Banana 3: website + Telegram, with the existing dual API/worker opt-in and server-side tariff gates.

No paid generation is used by these parity checks.
