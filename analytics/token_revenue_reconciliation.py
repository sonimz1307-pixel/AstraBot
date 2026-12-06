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
_SUCCESSFUL = {"success", "succeeded", "completed", "done"}
_ABORTED = {"failed", "cancelled", "canceled"}


def reconcile_yookassa_token_revenue(connection, *, payment_ids, generation_entries,
                                    replay_full_history=False):
    """Apply FIFO to an explicitly selected set of confirmed source records.

    The caller supplies payment IDs and independently verified generation
    evidence with persisted charge_ref, charge_reason and model. The default
    accepts successful jobs and stops on a linked refund. Full-history replay
    verifies all ledger rows and current balances for the selected owners, and
    requires a full refund for any failed or cancelled generation. This
    staging entry point requires an idle source connection.
    """
    if type(replay_full_history) is not bool:
        raise ValueError("Full-history replay must be explicitly enabled")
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
        status = generation.get("status")
        if not isinstance(status, str) or (
            status not in _SUCCESSFUL and (not replay_full_history or status not in _ABORTED)
        ):
            raise ValueError("Generation requires independently confirmed success")
        charge_ref = generation.get("charge_ref")
        reason = generation.get("charge_reason")
        model = generation.get("model")
        if not all(isinstance(value, str) and value.strip() for value in (charge_ref, reason, model)):
            raise ValueError("Generation requires charge_ref, charge_reason and model")
        charge_ref = charge_ref.strip()
        if charge_ref in generations:
            raise ValueError("Duplicate generation charge reference")
        generations[charge_ref] = (reason.strip(), model.strip(), status)

    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '3s'")
            cursor.execute(
                """
                SELECT p.payment_id, p.user_id, p.tokens, p.amount_rub,
                       p.state, p.provider_status, p.payment_type,
                       l.telegram_user_id, l.delta_tokens, l.reason, l.created_at,
                       l.ref_id::text, l.meta->>'payment_id', l.id::text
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
                       ledger.reason, ledger.created_at, ledger.id::text,
                       ARRAY (
                           SELECT refund.id::text FROM public.bot_balance_ledger refund
                            WHERE ledger.reason = requested.charge_reason
                              AND refund.reason = requested.refund_reason
                              AND (refund.ref_id = ledger.ref_id OR
                                   NULLIF(ledger.meta->>'ref_tag', '') = refund.meta->>'ref_tag')
                       ) AS refund_ids
                  FROM unnest(%s::text[], %s::text[], %s::text[])
                       AS requested(charge_ref, charge_reason, refund_reason)
                  JOIN public.bot_balance_ledger ledger ON ledger.ref_id::text = requested.charge_ref
                """,
                (list(generations), [reason for reason, _, _ in generations.values()],
                 [_GENERATION_REFUND_REASONS.get(reason) for reason, _, _ in generations.values()]),
            )
            charge_rows = cursor.fetchall()
            paid_topups, credit_ids = _confirmed_topups(payment_rows, payment_refs)
            token_debits, debit_ids, refunds_by_id = _confirmed_debits(
                charge_rows, generations, replay_full_history,
            )
            token_refunds = []
            if replay_full_history:
                owners = {item["user_id"] for item in [*paid_topups, *token_debits]}
                token_refunds = _verify_full_history(cursor, owners, credit_ids | debit_ids,
                                                    refunds_by_id)

    return attribute_paid_token_revenue(paid_topups=paid_topups, token_debits=token_debits,
                                        token_refunds=token_refunds)


def _confirmed_topups(payment_rows, payment_refs):
    paid_topups = {}
    credit_ids = set()
    for row in payment_rows:
        (payment_id, user_id, tokens, amount_rub, state, status, payment_type,
         credit_user, credit_tokens, reason, credited_at, ref_id, ledger_payment_id, ledger_id) = row
        if payment_id in paid_topups:
            raise ValueError("Payment credit is ambiguous")
        if (state, status, payment_type) != ("applied", "succeeded", "topup"):
            raise ValueError("Payment requires an applied, successful YooKassa top-up")
        if (user_id != credit_user or tokens != credit_tokens or reason != "yookassa_topup"
                or ref_id != payment_refs[payment_id] or ledger_payment_id != payment_id):
            raise ValueError("Payment and token credit evidence disagree")
        paid_topups[payment_id] = dict(payment_id=payment_id, user_id=user_id, tokens=tokens,
                                       amount_rub=amount_rub, credited_at=credited_at)
        credit_ids.add(ledger_id)
    if paid_topups.keys() != payment_refs.keys():
        raise ValueError("Payment or token credit evidence is missing")
    return list(paid_topups.values()), credit_ids


def _confirmed_debits(charge_rows, generations, replay_full_history):
    linked_refunds = {refund_id for row in charge_rows for refund_id in row[-1]}
    if linked_refunds and not replay_full_history:
        raise ValueError("Generation has linked token refund evidence; attribution is unresolved")

    token_debits = {}
    debit_ids = set()
    refunds_by_id = {}
    for ref_id, user_id, delta_tokens, reason, charged_at, ledger_id, refund_ids in charge_rows:
        if ledger_id in linked_refunds and not refund_ids:
            # A same-reference refund can also appear in the debit query.
            continue
        if ref_id in token_debits:
            raise ValueError("Generation charge is ambiguous")
        expected_reason, model, status = generations[ref_id]
        if reason != expected_reason or type(delta_tokens) is not int or delta_tokens >= 0:
            raise ValueError("Generation charge does not match a token debit")
        if status in _ABORTED and not refund_ids:
            raise ValueError("Aborted generation requires a linked full token refund")
        if len(refund_ids) > 1 or any(refund_id in refunds_by_id for refund_id in refund_ids):
            raise ValueError("Generation token refund is ambiguous")
        for refund_id in refund_ids:
            refunds_by_id[refund_id] = ref_id
        token_debits[ref_id] = dict(charge_id=ref_id, user_id=user_id, tokens=-delta_tokens,
                                    model=model, charged_at=charged_at)
        debit_ids.add(ledger_id)
    if token_debits.keys() != generations.keys():
        raise ValueError("Generation charge evidence is missing")
    return list(token_debits.values()), debit_ids, refunds_by_id


def _verify_full_history(cursor, owners, debit_and_credit_ids, refunds_by_id):
    if any(type(user_id) is not int or user_id <= 0 for user_id in owners):
        raise ValueError("Full history requires canonical billing owners")
    cursor.execute(
        """
        SELECT id::text, telegram_user_id, delta_tokens, created_at
          FROM public.bot_balance_ledger
         WHERE telegram_user_id = ANY(%s::bigint[])
         ORDER BY created_at, delta_tokens DESC
        """,
        (list(owners),),
    )
    history = cursor.fetchall()
    if {row[0] for row in history} != debit_and_credit_ids | refunds_by_id.keys():
        raise ValueError("Full balance history has missing or unclassified ledger entries")

    totals = dict.fromkeys(owners, 0)
    refunds = []
    for ledger_id, user_id, delta, created_at in history:
        if type(delta) is not int or created_at is None:
            raise ValueError("Full balance history contains an invalid entry")
        totals[user_id] += delta
        if totals[user_id] < 0:
            raise ValueError("Full balance history requires a verified zero opening balance")
        if ledger_id in refunds_by_id:
            refunds.append(dict(charge_id=refunds_by_id[ledger_id], user_id=user_id,
                                tokens=delta, refunded_at=created_at))

    cursor.execute(
        """
        SELECT telegram_user_id, balance_tokens FROM public.bot_user_balance
         WHERE telegram_user_id = ANY(%s::bigint[])
        """,
        (list(owners),),
    )
    balances = cursor.fetchall()
    if len(balances) != len(owners) or dict(balances) != totals:
        raise ValueError("Full ledger history does not match the recorded balance")
    return refunds
