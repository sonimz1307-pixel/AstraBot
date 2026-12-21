# Partner token rewards: unit economics

Status: planning estimate only. No reward-mode activation or migration of historical liabilities is authorized by this document.

## Verified historical acquisition cost

- NABEX purchased: 275,000 internal tokens.
- Paid: RUB 115,880.
- Implied historical acquisition cost: RUB 0.4213818182 per internal token.
- This is NABEX's wholesale/acquisition cost ratio (about 2.373 internal tokens acquired per RUB spent). It is **not** the number of tokens customers receive per RUB.

This is a historical average, not a current marginal-cost quote. The actual live calculation must use current provider cost and the current customer tariff mix.

## Current customer top-up packages

The current `TOPUP_PACKS` catalogue in `main.py` lists:

| Customer price | Paid tokens | Paid tokens per RUB |
|---:|---:|---:|
| RUB 65 | 5 | 0.07692 |
| RUB 210 | 20 | 0.09524 |
| RUB 580 | 60 | 0.10345 |
| RUB 940 | 100 | 0.10638 |
| RUB 1,800 | 200 | 0.11111 |

These package quantities are the current catalogue values inspected in source. No separate promotional bonus field is present in this top-up pack definition.

## Cash commission vs token reward

- Current cash commission policy: 10% of eligible top-ups.
- Proposed token reward: 10% of paid tokens in the customer purchase, excluding any separately granted bonus tokens; token rewards are non-withdrawable.

At the historical average acquisition cost of RUB 0.4213818182 per internal token, the per-package comparison is:

| Package | Cash commission (10%) | Token reward cost | Indicative direct-cost reduction |
|---|---:|---:|---:|
| RUB 65 / 5 tokens | RUB 6.50 | RUB 0.21 | 96.76% |
| RUB 210 / 20 tokens | RUB 21.00 | RUB 0.84 | 95.99% |
| RUB 580 / 60 tokens | RUB 58.00 | RUB 2.53 | 95.64% |
| RUB 940 / 100 tokens | RUB 94.00 | RUB 4.21 | 95.52% |
| RUB 1,800 / 200 tokens | RUB 180.00 | RUB 8.43 | 95.32% |

These are direct reward-cost estimates using the historical wholesale cost as a proxy. They are not yet measured net profit improvements. Actual marginal generation COGS on redeemed tokens may differ.

## Historical payment-volume scenario

Previously audited sample:
- T-Bank: RUB 51,460.
- YooKassa: RUB 24,425.
- Combined eligible payment volume: RUB 75,885.

At a 10% cash commission, comparable cash rewards would be RUB 7,588.50.

Because the exact package mix for this historical volume is not known, apply the current catalogue's low/high paid-token-per-RUB rates only as a range:
- estimated token reward quantity: about 584–843 internal tokens;
- acquisition-cost equivalent: about RUB 245.97–355.30;
- indicative direct reward-cost reduction: about RUB 7,233.20–7,342.53, or 95.32%–96.76%.

This is a scenario, not a measured saving. Do not book it as realized savings.

## Correct live formula

Let:
- V = eligible payment volume in RUB;
- k = paid customer tokens per RUB for the actual tariff mix (exclude bonus tokens);
- c = current marginal economic cost per internal token in RUB;
- r = partner reward rate (intended 10%).

Then:
- cash commission cost = V * 10%;
- token reward quantity = V * k * r;
- token reward economic cost = V * k * r * c;
- direct economic saving = V * (10% - k * r * c).

At current package rates k is approximately 0.0769–0.1111. Using historical acquisition cost c = RUB 0.4213818, direct reward cost is approximately 0.324%–0.468% of payment value, compared with 10% cash commission.

A positive direct-cost difference is therefore plausible under this historical cost proxy. Validate it using current weighted acquisition cost, actual package mix, redeemed reward-token generation COGS, payment fees, taxes, unused/expired balances, and incremental consumption before treating it as net profit.

## Accounting and migration safeguards

- Token rewards are non-cash and non-withdrawable; lower cash outflow is not identical to realized profit.
- Previously earned and unpaid cash liabilities remain payable unless reconciled and lawfully settled separately.
- Historical 15%, 20%, and 30% commission rows remain immutable for audit; the intended future rate is 10%.
- Do not count disputed historical overpayments as savings or recoveries.
- Do not activate token mode until the separate token purchase/event pipeline, provider evidence, refund/replay handling, and Telegram/site balance display pass staging end-to-end tests.

## Post-credit refund policy (pre-integration requirement)

A provider refund or reversal discovered after a token reward was credited is a manual-review event, not an automatic token debt.

1. Persist the provider observation monotonically. A later clean status response must not erase a previously observed refund/reversal.
2. Mark the purchase/reward summary as `review`; do not present it as verified/earned until the case is resolved.
3. Do not automatically debit the partner's token balance, create a negative balance, or infer debt from the original credited-token receipt. Fractional carry can mean one purchase generated no ledger row or that credited tokens were aggregated across purchases.
4. Reconcile the provider's current authoritative refund state, original payment amount/currency, reward event, receipt, token ledger, fractional carry, subsequent reward activity and any token spending. A refund amount that the provider does not expose must remain unknown; never invent it from a status label.
5. Keep the original receipt and provider evidence immutable/auditable. Resolve the case only through a separately reviewed, idempotent accounting action with an explicit reason and operator reference. Any adjustment must be recorded as its own ledger event; never rewrite or delete the original reward.
6. Until the review is resolved, do not automatically claw back from customer balances or offset unrelated historical RUB liabilities/payouts.

This is the fail-closed operating policy for the candidate pipeline. The implementation currently flags refunds and suppresses verified summaries, but intentionally does not perform the manual adjustment. The operator workflow and any adjustment RPC must be designed, tested on staging and separately approved before live token integration.
