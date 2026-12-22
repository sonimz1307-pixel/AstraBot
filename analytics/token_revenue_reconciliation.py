"""Read-only staging reconciliation of paid top-ups and generation debits."""

from collections import Counter
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from analytics.tbank_cash_import import _load_tbank_cash_inputs
from analytics.tbank_receipts import _verified_tbank_orders
from analytics.token_revenue_attribution import (
    _timestamp,
    attribute_paid_token_revenue,
    attribute_paid_token_revenue_for_period,
)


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
_NON_BONUS_REASON_MARKERS = (
    "topup", "top_up", "payment", "purchase", "subscription", "stars", "refund", "rollback",
    "transfer", "merge", "payout",
)


def reconcile_token_revenue(connection, *, payment_ids=(), generation_entries,
                            replay_full_history=False, verified_bonus_credits=(), tbank_manifest_path=None,
                            reporting_start_at=None, reporting_end_at=None, replay_staging_merges=False):
    """Apply FIFO to an explicitly selected set of confirmed source records.

    The caller supplies payment IDs and independently verified generation
    evidence with persisted charge_ref, charge_reason and model. The default
    accepts successful jobs with no linked refund and requires a single source
    ledger per billing owner. Full-history replay checks balances and all ledger
    rows for the selected owners, requires empty Telegram alias histories, and
    requires a full refund for any failed or cancelled generation.
    Recorded successful cash refunds leave the affected top-ups unresolved.
    T-Bank top-ups require full-history replay and verified absence of cash refunds.
    Optional timezone-aware reporting bounds select generation debits by ledger time.
    Verified bonus evidence must come from an independently checked non-sale source.
    Transfer replay is available only with the synthetic billing staging contract.
    This staging entry point requires an idle source connection.
    """
    if type(replay_full_history) is not bool:
        raise ValueError("Full-history replay must be explicitly enabled")
    if type(replay_staging_merges) is not bool or (replay_staging_merges and not replay_full_history):
        raise ValueError("Staging transfer replay requires explicit full-history replay")
    reporting_window = reporting_start_at is not None or reporting_end_at is not None
    if reporting_window:
        if not replay_full_history:
            raise ValueError("A reporting period requires full-history replay")
        start = _timestamp(reporting_start_at, "reporting start")
        end = _timestamp(reporting_end_at, "reporting end")
        if start >= end:
            raise ValueError("Reporting period start must precede end")
    if not isinstance(payment_ids, (list, tuple)) or not isinstance(generation_entries, (list, tuple)):
        raise ValueError("Payment IDs and generation entries must be lists or tuples")
    bonus_by_id = _indexed_bonus_evidence(verified_bonus_credits)
    if bonus_by_id and not replay_full_history:
        raise ValueError("Verified bonus credits require full-history replay")
    tbank_selection = None
    if tbank_manifest_path is not None:
        if not replay_full_history:
            raise ValueError("T-Bank top-ups require full-history replay")
        tbank_selection = _load_tbank_cash_inputs(tbank_manifest_path)
        if tbank_selection["expected_refund_ids"] != [] or tbank_selection["refund_entries"]:
            raise ValueError("T-Bank token revenue requires verified absence of cash refunds")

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
            if replay_staging_merges:
                cursor.execute("SELECT current_database()")
                if cursor.fetchone() != ("nabex_billing_staging",):
                    raise ValueError("Staging transfer replay requires the synthetic billing database")
            payment_rows = []
            if payment_refs:
                cursor.execute(
                    """
                    SELECT 1 FROM public.yookassa_refunds
                     WHERE payment_id = ANY(%s::text[]) AND status = 'succeeded'
                     LIMIT 1
                    """,
                    (list(payment_refs),),
                )
                if cursor.fetchone() is not None:
                    raise ValueError("YooKassa top-up has a recorded cash refund; token revenue is unresolved")
                cursor.execute(
                    """
                    SELECT p.payment_id, p.user_id, p.tokens, p.amount_rub,
                           p.state, p.provider_status, p.payment_type,
                           l.telegram_user_id, l.delta_tokens, l.reason, l.created_at,
                           l.ref_id::text, l.meta->>'payment_id', l.id::text
                      FROM unnest(%s::text[], %s::text[]) AS requested(payment_id, ref_id)
                      JOIN public.yookassa_payment_intents p ON p.payment_id = requested.payment_id
                      JOIN public.bot_balance_ledger l
                        ON l.ref_id::text = requested.ref_id OR (
                           l.meta->>'payment_id' = p.payment_id
                           AND l.reason IS DISTINCT FROM 'tbank_topup'
                           AND l.reason IS DISTINCT FROM 'tbank_subscription')
                    """,
                    (list(payment_refs), list(payment_refs.values())),
                )
                payment_rows = cursor.fetchall()
            tbank_topups, tbank_credit_ids = _confirmed_tbank_topups(cursor, tbank_selection)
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
            canonical_owners = _resolve_billing_owners(
                cursor, payment_rows, charge_rows, bonus_by_id, tbank_topups,
            )
            paid_topups, credit_ids = _confirmed_topups(payment_rows, payment_refs, canonical_owners)
            paid_topups.extend(tbank_topups)
            credit_ids.update(tbank_credit_ids)
            token_debits, debit_ids, refunds_by_id = _confirmed_debits(
                charge_rows, generations, replay_full_history, allow_multiple_refunds=replay_staging_merges,
            )
            if not replay_full_history:
                ledger_owner_by_billing_owner = {}
                for event in (*paid_topups, *token_debits):
                    ledger_owner = event["user_id"]
                    billing_owner = canonical_owners[ledger_owner]
                    previous_ledger_owner = ledger_owner_by_billing_owner.setdefault(billing_owner, ledger_owner)
                    if previous_ledger_owner != ledger_owner:
                        raise ValueError("Linked Telegram and Workspace ledgers require verified canonical FIFO replay")
                    event["user_id"] = billing_owner
            token_refunds = []
            bonus_credits = []
            transfers = []
            if replay_full_history:
                owners = set(canonical_owners.values())
                aliases = _verified_history_aliases(cursor, owners)
                transfer_ids = set()
                if replay_staging_merges:
                    transfers, transfer_ids = _verified_staging_merges(cursor, owners, aliases)
                refund_event_ids = _staging_refund_event_ids(cursor, refunds_by_id) if replay_staging_merges else {}
                active_aliases = {transfer["source_user_id"] for transfer in transfers}
                token_refunds, bonus_credits = _verify_full_history(
                    cursor, owners, aliases, credit_ids | debit_ids, refunds_by_id, bonus_by_id,
                    transfer_ids=transfer_ids, active_aliases=active_aliases, refund_event_ids=refund_event_ids,
                )
                debits_by_charge = {debit["charge_id"]: debit for debit in token_debits}
                refunded_totals = {}
                for refund in token_refunds:
                    charge_id = refund["charge_id"]
                    if (replay_staging_merges and refund["user_id"] != debits_by_charge[charge_id]["user_id"]
                            and "refund_event_id" not in refund):
                        raise ValueError("Staging cross-balance refund requires original charge evidence")
                    refunded_totals[charge_id] = refunded_totals.get(charge_id, 0) + refund["tokens"]
                for charge_id, total in refunded_totals.items():
                    charged = debits_by_charge[charge_id]["tokens"]
                    if total > charged:
                        raise ValueError("Total token refunds exceed the original debit")
                    if generations[charge_id][2] in _ABORTED and total != charged:
                        raise ValueError("Aborted generation requires a linked full token refund")

    events = dict(paid_topups=paid_topups, token_debits=token_debits,
                  token_refunds=token_refunds, bonus_credits=bonus_credits)
    if transfers:
        events["verified_balance_transfers"] = transfers
    history_verified = replay_full_history and bool(paid_topups or token_debits or bonus_credits)
    if reporting_window:
        result = attribute_paid_token_revenue_for_period(**events, start_at=start, end_at=end,
                                                        full_history_verified=history_verified)
        result["unattributed_tokens"] = result["unattributed_tokens_before_period_end"]
        selected_debits = [item for item in token_debits if start <= item["charged_at"] < end]
    else:
        result = attribute_paid_token_revenue(**events)
        selected_debits = token_debits
    result["charge_times"] = {item["charge_id"]: item["charged_at"] for item in selected_debits}
    result["full_history_verified"] = history_verified
    return result


reconcile_yookassa_token_revenue = reconcile_token_revenue


def _confirmed_tbank_topups(cursor, selection):
    if selection is None:
        return [], set()
    orders = _verified_tbank_orders(cursor, selection["order_ids"])
    paid_topups, credit_ids = [], set()
    for order_id, order in orders.items():
        if order["is_subscription"]:
            raise ValueError("T-Bank subscriptions require separate token revenue evidence")
        paid_topups.append(dict(payment_id="tb-" + order_id, user_id=order["user_id"],
                                tokens=order["tokens"], amount_rub=Decimal(order["amount_kopecks"]).scaleb(-2),
                                credited_at=order["credited_at"]))
        credit_ids.add(order["ledger_id"])
    return paid_topups, credit_ids


def _resolve_billing_owners(cursor, payment_rows, charge_rows, bonus_by_id, tbank_topups):
    """Resolve raw billing IDs using the same exact-account-first rule as billing_db.

    Exact workspace account IDs take precedence. Otherwise a Telegram ID must
    map to exactly one workspace account. Unmapped IDs retain legacy identity;
    ambiguous Telegram links are rejected rather than arbitrarily selecting one.
    """
    raw_ids = {bonus["user_id"] for bonus in bonus_by_id.values()}
    raw_ids.update(topup["user_id"] for topup in tbank_topups)
    for row in payment_rows:
        for index in (1, 7):
            if type(row[index]) is not int or row[index] <= 0:
                raise ValueError("Payment evidence requires positive billing owner IDs")
            raw_ids.add(row[index])
    for row in charge_rows:
        if type(row[1]) is not int or row[1] <= 0:
            raise ValueError("Generation evidence requires positive billing owner IDs")
        raw_ids.add(row[1])
    if not raw_ids:
        return {}

    cursor.execute(
        """
        SELECT id, telegram_user_id
          FROM public.workspace_accounts
         WHERE id = ANY(%s::bigint[])
            OR telegram_user_id = ANY(%s::bigint[])
        """,
        (list(raw_ids), list(raw_ids)),
    )
    exact_ids = set()
    linked = {}
    for account_id, telegram_id in cursor.fetchall():
        if account_id in raw_ids:
            exact_ids.add(account_id)
        if telegram_id in raw_ids:
            linked.setdefault(telegram_id, set()).add(account_id)

    return {raw_id: _resolve_workspace_owner(raw_id, exact_ids, linked) for raw_id in raw_ids}


def _resolve_workspace_owner(raw_id, exact_ids, linked):
    """Resolve a Telegram/account identifier only when its mapping is unique."""
    # Match the established billing_db rule: a real workspace account ID
    # wins over an equal numeric Telegram ID. Only non-exact IDs are resolved
    # through Telegram links, where ambiguity must fail closed.
    if raw_id in exact_ids:
        return raw_id
    candidates = linked.get(raw_id, set())
    if len(candidates) > 1:
        raise ValueError("Telegram billing owner maps to multiple workspace accounts")
    return next(iter(candidates)) if candidates else raw_id


def _verified_history_aliases(cursor, owners):
    """Find unambiguous aliases whose balances can be replayed independently."""
    owner_ids = list(owners)
    cursor.execute(
        """
        SELECT account.telegram_user_id,
               EXISTS (
                   SELECT 1 FROM public.workspace_accounts other
                    WHERE other.id <> account.id
                      AND (other.id = account.telegram_user_id
                           OR other.telegram_user_id = account.telegram_user_id)
               ),
               EXISTS (
                   SELECT 1 FROM public.bot_user_balance balance
                    WHERE balance.telegram_user_id = account.telegram_user_id
                      AND balance.balance_tokens IS DISTINCT FROM 0
               ), account.telegram_user_id = ANY(%s::bigint[])
          FROM public.workspace_accounts account
         WHERE (account.id = ANY(%s::bigint[]) OR account.telegram_user_id = ANY(%s::bigint[]))
           AND account.telegram_user_id > 0 AND account.telegram_user_id <> account.id
        """,
        (owner_ids, owner_ids, owner_ids),
    )
    aliases = set()
    for alias_id, ambiguous, has_balance, is_owner in cursor.fetchall():
        if ambiguous or has_balance or is_owner:
            raise ValueError("Full-history replay for linked accounts requires complete alias-ledger verification")
        aliases.add(alias_id)
    return aliases


def _indexed_bonus_evidence(credits):
    if not isinstance(credits, (list, tuple)):
        raise ValueError("Verified bonus credits must be a list or tuple")
    indexed = {}
    for credit in credits:
        if not isinstance(credit, dict):
            raise ValueError("Each verified bonus credit must be a mapping")
        ledger_id = credit.get("ledger_id")
        if not isinstance(ledger_id, str) or not ledger_id.strip() or ledger_id in indexed:
            raise ValueError("Missing or duplicate bonus ledger ID")
        reason = credit.get("reason")
        if (not isinstance(reason, str) or not reason.strip()
                or any(marker in reason.casefold() for marker in _NON_BONUS_REASON_MARKERS)):
            raise ValueError("Bonus credit requires a verified non-sale grant reason")
        user_id, tokens = credit.get("user_id"), credit.get("tokens")
        if any(type(value) is not int or value <= 0 for value in (user_id, tokens)):
            raise ValueError("Bonus credit requires a valid owner and positive token count")
        indexed[ledger_id] = credit
    return indexed


def _confirmed_topups(payment_rows, payment_refs, canonical_owners):
    paid_topups = {}
    credit_ids = set()
    for row in payment_rows:
        (payment_id, user_id, tokens, amount_rub, state, status, payment_type,
         credit_user, credit_tokens, reason, credited_at, ref_id, ledger_payment_id, ledger_id) = row
        if payment_id in paid_topups:
            raise ValueError("Payment credit is ambiguous")
        if (state, status, payment_type) != ("applied", "succeeded", "topup"):
            raise ValueError("Payment requires an applied, successful YooKassa top-up")
        if (canonical_owners[user_id] != canonical_owners[credit_user]
                or tokens != credit_tokens or reason != "yookassa_topup"
                or ref_id != payment_refs[payment_id] or ledger_payment_id != payment_id):
            raise ValueError("Payment and token credit evidence disagree")
        paid_topups[payment_id] = dict(payment_id=payment_id, user_id=credit_user, tokens=tokens,
                                       amount_rub=amount_rub, credited_at=credited_at)
        credit_ids.add(ledger_id)
    if paid_topups.keys() != payment_refs.keys():
        raise ValueError("Payment or token credit evidence is missing")
    return list(paid_topups.values()), credit_ids


def _confirmed_debits(charge_rows, generations, replay_full_history, *, allow_multiple_refunds=False):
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
        if ((len(refund_ids) > 1 and not allow_multiple_refunds)
                or any(refund_id in refunds_by_id for refund_id in refund_ids)):
            raise ValueError("Generation token refund is ambiguous")
        for refund_id in refund_ids:
            refunds_by_id[refund_id] = ref_id
        token_debits[ref_id] = dict(charge_id=ref_id, user_id=user_id, tokens=-delta_tokens,
                                    model=model, charged_at=charged_at)
        debit_ids.add(ledger_id)
    if token_debits.keys() != generations.keys():
        raise ValueError("Generation charge evidence is missing")
    return list(token_debits.values()), debit_ids, refunds_by_id


def _verified_staging_merges(cursor, owners, aliases):
    cursor.execute(
        """
        SELECT m.ref_id::text, m.source_user_id, m.target_user_id,
               m.tokens, m.transferred_at, account.telegram_user_id
          FROM billing_stage.balance_merges m
          LEFT JOIN public.workspace_accounts account ON account.id = m.target_user_id
         WHERE m.source_user_id = ANY(%s::bigint[]) OR m.target_user_id = ANY(%s::bigint[])
        """,
        (list(owners | aliases), list(owners | aliases)),
    )
    merges = cursor.fetchall()
    if not merges:
        return [], set()
    cursor.execute(
        """
        SELECT ref_id, id::text, telegram_user_id, delta_tokens, created_at, reason
          FROM public.bot_balance_ledger
         WHERE ref_id = ANY(%s::text[])
        """,
        ([row[0] for row in merges],),
    )
    rows_by_ref = {}
    for ref, ledger_id, user_id, delta, at, reason in cursor.fetchall():
        rows_by_ref.setdefault(ref, {})[ledger_id] = (user_id, delta, at, reason)

    transfers = []
    ledger_ids = set()
    for ref, source, target, tokens, at, linked_telegram in merges:
        expected_ref = str(uuid5(NAMESPACE_URL, f"astrabot:balance-merge:{source}->{target}"))
        rows = rows_by_ref.get(ref, {})
        if (source not in aliases or target not in owners or linked_telegram != source
                or ref != expected_ref or type(tokens) is not int or tokens <= 0 or len(rows) != 2
                or set(rows.values()) != {(source, -tokens, at, "balance_merge_debit"),
                                          (target, tokens, at, "balance_merge_credit")}):
            raise ValueError("Staging merge does not match the linked ledger debit and credit")
        transfers.append(dict(transfer_id=ref, source_user_id=source, target_user_id=target,
                              tokens=tokens, transferred_at=at))
        ledger_ids.update(rows)
    return transfers, ledger_ids


def _staging_refund_event_ids(cursor, refunds_by_id):
    multiple = {charge for charge, count in Counter(refunds_by_id.values()).items() if count > 1}
    if not refunds_by_id:
        return {}
    requested = {ledger_id for ledger_id, charge in refunds_by_id.items() if charge in multiple}
    cursor.execute("""
        SELECT id::text, ref_id, meta->>'refund_event_id', meta->>'refund_charge_ref',
               meta ? 'refund_confirmation_conflict'
          FROM public.bot_balance_ledger WHERE id::text = ANY(%s::text[])
        """, (list(refunds_by_id),))
    events = {}
    for ledger_id, ref, event_id, charge_ref, confirmation_conflict in cursor.fetchall():
        if confirmation_conflict:
            raise ValueError("Staging refund has conflicting original charge confirmations")
        if event_id is None and charge_ref is None:
            continue
        if not event_id or not event_id.strip() or ref != event_id:
            raise ValueError("Generation token refund is ambiguous")
        if charge_ref != refunds_by_id[ledger_id]:
            raise ValueError("Staging refund evidence does not match the original charge reference")
        events[ledger_id] = event_id
    if not requested <= events.keys() or len(set(events.values())) != len(events):
        raise ValueError("Generation token refund is ambiguous")
    return events


def _verify_full_history(cursor, owners, aliases, debit_and_credit_ids, refunds_by_id, bonus_by_id,
                         *, transfer_ids=frozenset(), active_aliases=frozenset(), refund_event_ids=None):
    history_owners = owners | aliases
    ordinary_ids = debit_and_credit_ids | refunds_by_id.keys()
    if ordinary_ids & bonus_by_id.keys():
        raise ValueError("Bonus credit overlaps another classified ledger event")
    classified_ids = ordinary_ids | bonus_by_id.keys()
    if classified_ids & transfer_ids:
        raise ValueError("Balance transfer overlaps another classified ledger event")
    cursor.execute(
        """
        SELECT id::text, telegram_user_id, delta_tokens, created_at, reason,
               NULLIF(meta->>'payment_id', '')
          FROM public.bot_balance_ledger
         WHERE telegram_user_id = ANY(%s::bigint[])
         ORDER BY created_at, delta_tokens DESC
        """,
        (list(history_owners),),
    )
    history = cursor.fetchall()
    unresolved_aliases = aliases - active_aliases
    if any(row[1] in unresolved_aliases for row in history):
        raise ValueError(
            "Linked account alias history requires canonical FIFO replay"
        )
    if {row[0] for row in history} != classified_ids | transfer_ids:
        raise ValueError("Full balance history has missing or unclassified ledger entries")

    totals = dict.fromkeys(history_owners, 0)
    refunds = []
    bonuses = []
    seen_timestamps = set()
    for ledger_id, user_id, delta, created_at, reason, payment_id in history:
        if type(delta) is not int or created_at is None:
            raise ValueError("Full balance history contains an invalid entry")
        timestamp_key = (user_id, created_at)
        if timestamp_key in seen_timestamps:
            raise ValueError("Full balance history contains ambiguous same-timestamp entries")
        seen_timestamps.add(timestamp_key)
        totals[user_id] += delta
        if totals[user_id] < 0:
            raise ValueError("Full balance history requires a verified zero opening balance")
        if ledger_id in refunds_by_id:
            if delta <= 0:
                raise ValueError("Token refund must credit a positive quantity")
            refund = dict(charge_id=refunds_by_id[ledger_id], user_id=user_id, tokens=delta, refunded_at=created_at)
            if refund_event_ids and ledger_id in refund_event_ids:
                refund["refund_event_id"] = refund_event_ids[ledger_id]
            refunds.append(refund)
        if ledger_id in bonus_by_id:
            evidence = bonus_by_id[ledger_id]
            if payment_id is not None or (user_id, delta, created_at, reason) != (
                evidence["user_id"], evidence["tokens"], evidence.get("credited_at"), evidence["reason"],
            ):
                raise ValueError("Verified bonus credit does not match the balance ledger")
            bonuses.append(dict(bonus_id=ledger_id, user_id=user_id, tokens=delta, credited_at=created_at))

    cursor.execute(
        """
        SELECT telegram_user_id, balance_tokens FROM public.bot_user_balance
         WHERE telegram_user_id = ANY(%s::bigint[])
        """,
        (list(history_owners),),
    )
    balance_rows = cursor.fetchall()
    balances = dict(balance_rows)
    required_balances = owners | {row[1] for row in history}
    if (len(balances) != len(balance_rows) or not required_balances <= balances.keys()
            or any(totals[user_id] != balances.get(user_id, 0) for user_id in history_owners)):
        raise ValueError("Full ledger history does not match the recorded balance")
    return refunds, bonuses
