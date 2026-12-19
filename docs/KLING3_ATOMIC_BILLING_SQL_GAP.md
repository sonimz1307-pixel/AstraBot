# Kling 3.0 New — atomic billing SQL compatibility gap

Status: review note only. This file is not a migration and must not be executed.

## Confirmed application contract

The Kling Telegram handler calls:

- `nabex_wan3_charge_once(bigint, integer, text, uuid, jsonb, uuid)`
  - source ledger reason: `kling3_kie_create`
- `nabex_seedance25_refund_once(bigint, integer, text, uuid, jsonb, uuid)`
  - refund ledger reason: `kling3_kie_refund`

The Python refund allowlist maps `kling3_kie_refund` to `kling3_kie_create` and verifies the exact source user, ref UUID, negative delta and amount before calling the RPC.

## Mismatch found in committed SQL review candidates

The candidate `docs/NANO_BANANA_3_CHARGE_CANDIDATE.sql` currently:

- permits only `wan3_video`, `seedance25_video`, and `nano_banana_3`;
- searches existing charge rows only for those three reasons;
- has no Kling-specific metadata validation or recovery marker branch.

Therefore it does not accept `kling3_kie_create` as written.

The main-branch review candidate `docs/ATOMIC_REFUND_SOURCE_CANDIDATE.sql` currently:

- maps Seedance, Wan, HappyWan, Nano Banana and GPT Image refund reasons;
- does not map `kling3_kie_refund`;
- does not include `kling3_kie_create` among recognized source debit reasons;
- does not include `kling3_kie_refund` among recognized existing credits.

Therefore it does not accept Kling refunds as written.

These are review-candidate files, not proof of the live database function definitions. The deployed PostgreSQL RPCs have not been queried or modified.

## Required contract before any deployment

1. Obtain the exact deployed definitions, signatures, owners, SECURITY DEFINER settings, search_path and grants for both RPCs through an explicitly approved read-only database inspection.
2. Confirm the charge RPC allows `kling3_kie_create`, serializes concurrent calls on the stable `ref_id`, checks balance and inserts the debit in the same transaction, and returns a stable idempotent result on replay.
3. Confirm the refund RPC maps `kling3_kie_refund` exclusively to `kling3_kie_create`, verifies exactly one matching negative source debit for the same canonical user and amount, rejects conflicting/legacy credits, serializes concurrent refunds, and credits balance plus inserts the refund ledger row in one transaction.
4. Confirm service-role-only execution and preserve existing ACLs; no grants to `anon` or `authenticated`.
5. Add disposable PostgreSQL regression fixtures for:
   - same-key concurrent duplicate charges;
   - same-key concurrent duplicate refunds;
   - wrong user, wrong amount, wrong source reason and missing source debit;
   - conflicting source rows and pre-existing refund credits;
   - transaction rollback if ledger insertion fails;
   - lost RPC response followed by safe retry;
   - charge/refund metadata and recovery marker consistency.
6. Only after independent review and explicit database-change authorization, prepare a migration candidate with a baseline guard matching the actual deployed RPC definition. Do not execute it as part of this PR.

## Safety boundary

- This note changes repository documentation only.
- No Supabase connection, SQL execution, schema change, Production deployment, customer balance mutation or paid generation was performed.
- PR #101 must remain draft and must not be merged or deployed until the database contract and CI are independently verified.
