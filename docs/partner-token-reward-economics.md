# Partner token rewards: corrected unit economics

Status: planning estimate only. No reward-mode activation or migration of historical liabilities is authorized by this document.

## Verified historical acquisition reference

- Purchased: 275,000 NABEX tokens.
- Paid: RUB 115,880.
- Implied historical acquisition cost: RUB 0.4213818182 per token.
- Implied token quantity per RUB: 2.373144632 tokens per RUB.

These are historical averages, not a current marginal-cost quote. The actual live calculation must use the current tariff mix and marginal token acquisition cost.

## Policy comparison

- Current cash commission policy: 10% of eligible top-ups.
- Proposed token reward: 10% of the paid token quantity (bonuses excluded), with no cash withdrawal.
- If the average token acquisition cost remains RUB 0.4213818182 and the customer receives tokens at the historical average ratio of 2.373144632 tokens per RUB, then the direct economic cost of the token reward is also 10% of payment value.

For a RUB 100 eligible purchase under that historical average:
- cash commission: RUB 10.00;
- paid tokens delivered to customer: about 237.3145;
- partner reward at 10%: about 23.7314 tokens;
- acquisition-cost equivalent of reward: RUB 10.00.

Therefore, the token program does **not** create a 57.86% direct-cost saving under the observed historical acquisition ratio. The prior 57.86% estimate incorrectly assumed one token per RUB and is superseded.

## Historical sample (scenario, not measured saving)

Previously audited payment volume:
- T-Bank: RUB 51,460.
- YooKassa: RUB 24,425.
- Combined: RUB 75,885.

At a 10% cash commission, the comparable cash reward is RUB 7,588.50.

At the historical average acquisition ratio:
- implied paid token quantity: about 180,086.08 tokens;
- partner reward at 10%: about 18,008.61 tokens;
- acquisition-cost equivalent: about RUB 7,588.50.

Direct economic-cost difference at the historical average: approximately RUB 0, before payment fees, actual marginal COGS, redemption behavior, taxes, and timing effects.

## What may improve

The token program can still improve:
- cash flow and liquidity, because rewards are not withdrawn as RUB;
- cash payout administration and bank transfer costs;
- partner retention and product usage;
- contribution margin if actual marginal generation COGS for redeemed reward tokens is materially below the acquisition-cost proxy.

These are potential benefits, not yet measured savings. Token rewards create a service-delivery liability and may trigger generation costs when redeemed. Do not equate lower cash outflow with lower economic cost.

## Correct live formula

Let:
- V = eligible payment volume in RUB;
- k = paid tokens per RUB for the actual tariff mix (exclude bonus tokens);
- c = current marginal economic cost per token in RUB;
- r = partner reward rate (intended 10%).

Then:
- cash commission cost = V * 10%;
- token reward quantity = V * k * r;
- token reward economic cost = V * k * r * c;
- direct economic saving = V * (10% - k * r * c).

At k = 2.373144632 and c = RUB 0.4213818182, the token reward economic cost is RUB 0.10 per RUB of eligible payment, equal to a 10% cash commission.

A positive saving exists only if measured marginal token COGS, tariff mix, and redemption costs support it. Use actual paid-token quantities, exclude bonuses, and include model-specific generation costs, payment fees, taxes, unused/expired balances, and incremental consumption.

## Accounting and migration safeguards

- Token rewards are non-cash and non-withdrawable; do not describe them as cash-equivalent savings.
- Previously earned and unpaid cash liabilities remain payable unless reconciled and lawfully settled separately.
- Historical 15%, 20%, and 30% commission rows remain immutable for audit; the intended future rate is 10%.
- Do not count disputed historical overpayments as savings or recoveries.
- Do not activate token mode until commission-only DB operation, provider evidence, refund/replay handling, and Telegram/site balance display pass staging end-to-end tests.
