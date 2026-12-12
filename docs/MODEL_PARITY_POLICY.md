# New Model and Feature Parity Policy

**Effective for all future NABEX / AstraBot model releases.**

## Rule

A new AI model, provider, mode, or generation capability is not considered released when it is available only on the NABEX website or only in Telegram.

The default release target is both channels:

1. **NABEX website** — the relevant Workspace or standalone studio.
2. **Telegram** — the AstraBot chat flow and/or a Telegram Mini App launched from the bot, whichever is the appropriate user experience for that feature.

If one channel cannot support a capability, mark the release **PARTIAL**, explain the limitation, and do not announce it as fully available across NABEX.

## Required parity

For each channel, verify all applicable items:

- Model/provider is selectable and has a clear name.
- Supported generation modes and parameters match provider capabilities.
- Reference files, formats, limits, and validation are handled consistently.
- The displayed tariff comes from the server; website and Telegram show the same customer price.
- The user sees progress, final results, and actionable errors.
- Results appear in the appropriate history or delivery flow.
- Account ownership and access checks are enforced.

## Shared backend and billing contract

Prefer one canonical model/provider identifier and a shared server-side contract. Channel-specific UI adapters must not create independent pricing or billing rules.

Every paid flow must have:

- Server-side price validation before debit.
- One stable request/job ID and idempotent submission/debit.
- Durable provider task ID persistence and safe recovery.
- No blind resubmission when provider submission outcome is uncertain.
- Refunds only for confirmed terminal failures, with idempotent settlement.
- Provider usage evidence captured where available for cost analytics.

## Required tests

A release must include tests for the applicable website and Telegram paths:

- UI selection, modes, parameters, references, and validation.
- API request contract and server-side tariff consistency.
- Telegram chat/Mini App payload routing and result delivery.
- Worker queue consumer, task ID persistence, restart recovery, and duplicate protection.
- Insufficient balance, provider rejection, terminal failure, and safe refund.
- User/account ownership and access control.

CI must use mocks, fixtures, and disposable infrastructure. Do not run paid provider generations in CI.

## Release gate

A model can be marked **READY** only when:

1. Website path is implemented and tested.
2. Telegram path is implemented and tested.
3. Relevant workers and queues are deployed and healthy in the intended environment.
4. Pricing and billing behavior match across channels.
5. The parity checklist in the pull request is complete.

If any requirement is missing, use **PARTIAL — WEBSITE ONLY**, **PARTIAL — TELEGRAM ONLY**, or **PARTIAL — BACKEND READY / UI MISSING** as appropriate.

Production deployment, enabling paid generation, and real paid smoke tests remain subject to the project's existing explicit-approval rules. Prefer existing services and workers; do not add paid infrastructure just to achieve parity.

## Ownership of the checklist

The person adding a model owns both channel integrations and their tests. The release reviewer must check the actual user-facing paths, not just the presence of backend adapters or environment-variable names.
