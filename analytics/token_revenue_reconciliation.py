"""Read-only staging reconciliation of YooKassa top-ups and generation debits."""

from uuid import NAMESPACE_URL, uuid5

from analytics.token_revenue_attribution import attribute_paid_token_revenue


# These billing paths preserve the charge reference when they return tokens.
_GENERATION_REFUND_REASONS = {
    "grok_video": "grok_video_refund",
    "kling_hold": "kling_rollback",
    "kling3_kie_create": "kling3_kie_refund",
    "kling3_turbo_create": "kling3_turbo_refund",
    "seedance25_video": "seedance25_video_refund",
    "suno_generation": "suno_refund",
    "veo31_fast_relax_video": "veo31_fast_relax_video_refund",
    "wan3_video": "wan3_video_refund",
    "workspace_music": "workspace_music_refund",
}


def reconcile_yookassa_token_revenue(connection, *, payment_ids, generation_entries):
    """Apply FIFO to an explicitly selected set of confirmed source records.

    The caller supplies payment IDs and independently verified successful
    generation evidence with persisted charge_ref, charge_reason and model.
    A linked refund blocks attribution until the balance history is reconciled.
    The selection alone cannot establish complete balance history. This entry
    point is for staging comparisons and requires an idle source connection.
    """
    if not isinstance(payment_ids, (list, tuple)) or not isinstance(generation_entries, (list, tuple)):
        raise ValueError("Payment IDs and generation entries must be lists or tuples")

    payment_refs = {}
    for payment_id in payment_ids:
        if not isinstance(payment_id, str) or not payment_id.strip() or payment_id != payment_id.strip():
            raise ValueError("Each payment requires a canonical payment ID")
        if payment_id in payment_refs:
            raise ValueError("Duplicate payment ID")
        payment_refs[payment_id] = str(uuid5(NAMESPACE_URL, f"nabex:yookassa:{payment_id}"))

    generations = {}
    for generation in generation_entries:
        if not isinstance(generation, dict):
            raise ValueError("Each generation must be a mapping")
        if generation.get("status") not in ("success", "succeeded", "completed", "done"):
            raise ValueError("Generation requires independently confirmed success")
        charge_ref = generation.get("charge_ref")
        reason = generation.get("charge_reason")
        model = generation.get("model")
        if not all(isinstance(value, str) and value.strip() for value in (charge_ref, reason, model)):
            raise ValueError("Generation requires charge_ref, charge_reason and model")
        charge_ref = charge_ref.strip()
        if charge_ref in generations:
            raise ValueError("Duplicate generation charge reference")
        generations[charge_ref] = (reason.strip(), model.strip())

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT p.payment_id, p.user_id, p.tokens, p.amount_rub,
                       p.state, p.provider_status, p.payment_type,
                       l.telegram_user_id, l.delta_tokens, l.reason, l.created_at,
                       l.ref_id::text, l.meta->>'payment_id'
                  FROM unnest(%s::text[], %s::text[]) AS requested(payment_id, ref_id)
                  JOIN public.yookassa_payment_intents p ON p.payment_id = requested.payment_id
                  JOIN public.bot_balance_ledger l
                    ON l.ref_id::text = requested.ref_id OR l.meta->>'payment_id' = p.payment_id
                """,
                (list(payment_refs), list(payment_refs.values())),
            )
            payment_rows = cursor.fetchall()
            cursor.execute(
                """
                SELECT ledger.ref_id::text, ledger.telegram_user_id, ledger.delta_tokens,
                       ledger.reason, ledger.created_at,
                       EXISTS (
                           SELECT 1 FROM public.bot_balance_ledger refund
                            WHERE refund.reason = requested.refund_reason
                              AND (refund.ref_id = ledger.ref_id OR
                                   NULLIF(ledger.meta->>'ref_tag', '') = refund.meta->>'ref_tag')
                       ) AS has_refund_evidence
                  FROM unnest(%s::text[], %s::text[]) AS requested(charge_ref, refund_reason)
                  JOIN public.bot_balance_ledger ledger ON ledger.ref_id::text = requested.charge_ref
                """,
                (list(generations), [_GENERATION_REFUND_REASONS.get(reason)
                                     for reason, _ in generations.values()]),
            )
            charge_rows = cursor.fetchall()

    paid_topups = {}
    for row in payment_rows:
        (payment_id, user_id, tokens, amount_rub, state, status, payment_type,
         credit_user, credit_tokens, reason, credited_at, ref_id, ledger_payment_id) = row
        if payment_id in paid_topups:
            raise ValueError("Payment credit is ambiguous")
        if (state, status, payment_type) != ("applied", "succeeded", "topup"):
            raise ValueError("Payment requires an applied, successful YooKassa top-up")
        if (user_id != credit_user or tokens != credit_tokens or reason != "yookassa_topup"
                or ref_id != payment_refs[payment_id] or ledger_payment_id != payment_id):
            raise ValueError("Payment and token credit evidence disagree")
        paid_topups[payment_id] = dict(payment_id=payment_id, user_id=user_id, tokens=tokens,
                                       amount_rub=amount_rub, credited_at=credited_at)
    if paid_topups.keys() != payment_refs.keys():
        raise ValueError("Payment or token credit evidence is missing")

    if any(row[-1] for row in charge_rows):
        raise ValueError("Generation has linked token refund evidence; attribution is unresolved")

    token_debits = {}
    for ref_id, user_id, delta_tokens, reason, charged_at, _ in charge_rows:
        if ref_id in token_debits:
            raise ValueError("Generation charge is ambiguous")
        expected_reason, model = generations[ref_id]
        if reason != expected_reason or type(delta_tokens) is not int or delta_tokens >= 0:
            raise ValueError("Generation charge does not match a token debit")
        token_debits[ref_id] = dict(charge_id=ref_id, user_id=user_id, tokens=-delta_tokens,
                                    model=model, charged_at=charged_at)
    if token_debits.keys() != generations.keys():
        raise ValueError("Generation charge evidence is missing")

    return attribute_paid_token_revenue(paid_topups=list(paid_topups.values()),
                                        token_debits=list(token_debits.values()))
