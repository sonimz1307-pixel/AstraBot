## Summary

- Provider / model:
- Canonical model ID:
- Release status: `READY` / `PARTIAL` (explain below)

## Channel parity

- [ ] NABEX website UI is selectable and wired to the backend.
- [ ] Telegram delivery path is available through the bot chat and/or a bot-launched Mini App.
- [ ] Both channels expose the supported modes and settings.
- [ ] Reference uploads, limits, and validation are covered in both channels.
- [ ] Both channels use the same server-side tariff and customer price.
- [ ] Progress, results, history, and user-facing errors are handled in both channels.

## Billing and reliability

- [ ] Server validates the quote before debit.
- [ ] Stable request/job ID and duplicate-submission protection are implemented.
- [ ] Provider task ID is persisted and recoverable after worker restart.
- [ ] Uncertain provider submissions are not blindly repeated.
- [ ] Confirmed terminal failures use idempotent refunds.
- [ ] Provider usage evidence is captured for cost analytics where available.

## Tests

- [ ] Website UI / request tests pass.
- [ ] Telegram chat or Mini App routing / delivery tests pass.
- [ ] Worker / queue / recovery tests pass.
- [ ] Pricing, insufficient-balance, failure, and refund tests pass.
- [ ] CI does not call paid provider generation endpoints.

## Staging and release

- [ ] Relevant staging API and worker paths were checked.
- [ ] Both channel paths were checked without paid generation, where possible.
- [ ] No production deployment or paid smoke test was performed without explicit approval.
- [ ] Documentation and model parity status were updated.

## Partial release explanation

If either channel is not ready, state exactly what is missing, which users are affected, and what must pass before the model can be announced as fully released.
