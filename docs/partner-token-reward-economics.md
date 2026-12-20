# Partner token rewards: unit economics

Status: planning estimate only. This document does not authorize switching partner rewards or changing historical liabilities.

## Current policy and proposed policy

- Cash commission policy: 10% of eligible top-ups.
- Proposed reward: 10% of purchased NABEX tokens, with no cash withdrawal.
- Historical token acquisition reference: 275,000 tokens purchased for RUB 115,880.
- Implied acquisition cost: RUB 115,880 / 275,000 = RUB 0.4213818 per token.

## Illustrative comparison

For an eligible purchase of RUB 100, assuming the package delivers 100 tokens (1 token per RUB of purchase):

| Measure | Cash program | Token program |
| --- | ---: | ---: |
| Partner reward | RUB 10.00 | 10 tokens |
| Estimated direct acquisition cost | RUB 10.00 cash outflow | RUB 4.21 token cost |
| Estimated difference | — | RUB 5.79 |

Under those assumptions, direct reward cost falls by about 57.86% versus a 10% cash commission.

## Historical sample (not a forecast)

A previously audited sample contained:
- T-Bank eligible payment volume: RUB 51,460.
- YooKassa eligible payment volume: RUB 24,425.
- Combined payment volume: RUB 75,885.

At a 10% cash commission, the comparable cash reward would be RUB 7,588.50.

If, and only if, the eligible purchases represent one purchased token per RUB and rewards are 10% of that token quantity:
- token reward quantity: 7,588.5 tokens;
- estimated acquisition cost: RUB 3,197.66;
- estimated direct-cost difference: RUB 4,390.84.

This is a scenario calculation, not a measured saving and not a claim about actual historical payouts.

## Formula for the live calculation

Let:
- V = eligible payment volume in RUB;
- k = purchased tokens per RUB for the actual tariff mix;
- c = current marginal cost per token in RUB;
- r = reward rate (currently intended to be 10%).

Then:
- cash commission cost = V * 10%;
- token reward quantity = V * k * r;
- token reward cost = V * k * r * c;
- estimated direct saving = V * (10% - k * r * c).

Use actual package token quantities and a current weighted marginal cost, not the historical average acquisition cost, for a production forecast. Model-specific generation cost, payment fees, taxes, unused/expired balances, and incremental consumption must be included before treating this as net profit improvement.

## Accounting and migration safeguards

- Token rewards are non-cash and non-withdrawable; do not describe them as cash-equivalent savings.
- Previously earned and unpaid cash liabilities remain payable unless reconciled and lawfully settled separately.
- Historical 15%, 20%, and 30% commission rows must remain immutable for audit; the operative future rate is 10%.
- Do not count disputed historical overpayments as savings or recoveries.
- Do not activate token mode until commission-only DB operation, provider evidence, refund/replay handling, and Telegram/site balance display pass staging end-to-end tests.
