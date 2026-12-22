"""Read-only discovery of period-scoped token revenue inputs.

This module deliberately returns blockers instead of certifying completeness.
It enumerates the source ledger for a bounded period and resolves provider task
metadata from the isolated analytics evidence store. No writes or API calls.
"""
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

from analytics.token_revenue_reconciliation import _GENERATION_REFUND_REASONS

_TBANK_REASONS = {"tbank_topup", "tbank_subscription"}
_REFUND_REASONS = set(_GENERATION_REFUND_REASONS.values())
_TERMINAL_STATUSES = {"success", "succeeded", "completed", "done", "failed", "cancelled", "canceled"}


def discover_token_revenue_scope(billing, staging, *, period_start, period_end):
    """Discover period events using injected idle read-only connections.

    Returns explicit YooKassa payment IDs, provider generation entries, touched
    billing owners, and blockers. A caller must still supply independently
    verified bonus evidence and a T-Bank settlement manifest where applicable.
    """
    start = _aware_timestamp(period_start, "period_start")
    end = _aware_timestamp(period_end, "period_end")
    if start >= end:
        raise ValueError("Reporting period start must precede end")

    with billing.transaction():
        with billing.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '5s'")
            cursor.execute(
                """
                SELECT id::text, telegram_user_id, delta_tokens, reason,
                       ref_id::text, meta, created_at
                  FROM public.bot_balance_ledger
                 WHERE created_at >= %s AND created_at < %s
                 ORDER BY created_at, id
                """,
                (start, end),
            )
            period_rows = cursor.fetchall()
            # FIFO attribution for this period needs the owners' entire token
            # history: older top-ups can fund current-period generations.
            period_owners = {
                row[1] for row in period_rows
                if type(row[1]) is int and row[1] > 0
            }
            if period_owners:
                cursor.execute(
                    """
                    SELECT id::text, telegram_user_id, delta_tokens, reason,
                           ref_id::text, meta, created_at
                      FROM public.bot_balance_ledger
                     WHERE telegram_user_id = ANY(%s::bigint[])
                     ORDER BY created_at, id
                    """,
                    (sorted(period_owners),),
                )
                rows = cursor.fetchall()
                # A Workspace account can have a distinct Telegram ledger
                # identity. Until both histories can be replayed together,
                # report the alias explicitly and refuse completeness.
                cursor.execute(
                    """
                    SELECT account.id, account.telegram_user_id,
                           EXISTS (
                               SELECT 1 FROM public.workspace_accounts other
                                WHERE other.id <> account.id
                                  AND (other.id = account.telegram_user_id
                                       OR other.telegram_user_id = account.telegram_user_id)
                           ) AS alias_is_ambiguous,
                           EXISTS (
                               SELECT 1 FROM public.bot_user_balance balance
                                WHERE balance.telegram_user_id = account.telegram_user_id
                                  AND balance.balance_tokens IS DISTINCT FROM 0
                           ) AS alias_has_nonzero_balance
                      FROM public.workspace_accounts account
                     WHERE (account.id = ANY(%s::bigint[])
                            OR account.telegram_user_id = ANY(%s::bigint[]))
                       AND account.telegram_user_id IS NOT NULL
                       AND account.telegram_user_id > 0
                       AND account.telegram_user_id <> account.id
                    """,
                    (sorted(period_owners), sorted(period_owners)),
                )
                linked_accounts = cursor.fetchall()
                linked_history_ids = set()
                for account_id, telegram_id, ambiguous, has_balance in linked_accounts:
                    if (type(account_id) is int and account_id > 0
                            and type(telegram_id) is int and telegram_id > 0
                            and account_id != telegram_id
                            and not ambiguous and not has_balance):
                        linked_history_ids.update((account_id, telegram_id))
                linked_history_ids.difference_update(period_owners)
                if linked_history_ids:
                    cursor.execute(
                        """
                        SELECT id::text, telegram_user_id, delta_tokens, reason,
                               ref_id::text, meta, created_at
                          FROM public.bot_balance_ledger
                         WHERE telegram_user_id = ANY(%s::bigint[])
                         ORDER BY created_at, id
                        """,
                        (sorted(linked_history_ids),),
                    )
                    rows.extend(cursor.fetchall())
            else:
                rows = []
                linked_accounts = []

    payment_ids = set()
    charge_refs = {}
    owners = set()
    history_ids = [row[0] for row in rows]
    period_ids = [row[0] for row in period_rows]
    blockers = []
    if not period_rows:
        blockers.append({
            "reason": "empty_ledger_period_requires_independent_zero_activity_evidence",
        })
    if len(history_ids) != len(set(history_ids)):
        blockers.append({"reason": "duplicate_ledger_id_in_owner_history"})
    if len(period_ids) != len(set(period_ids)):
        blockers.append({"reason": "duplicate_ledger_id_in_reporting_period"})
    linked_workspace_aliases = []
    eligible_alias_ids = set()
    transfer_accounts = {}
    for account_id, telegram_id, ambiguous, has_balance in linked_accounts:
        if (type(account_id) is not int or account_id <= 0
                or type(telegram_id) is not int or telegram_id <= 0):
            blockers.append({"reason": "invalid_workspace_account_identity_mapping"})
            continue
        if account_id != telegram_id:
            linked_workspace_aliases.append({
                "account_id": account_id,
                "telegram_user_id": telegram_id,
            })
            if ambiguous:
                blockers.append({
                    "account_id": account_id,
                    "telegram_user_id": telegram_id,
                    "reason": "linked_workspace_alias_is_ambiguous",
                })
            elif has_balance:
                blockers.append({
                    "account_id": account_id,
                    "telegram_user_id": telegram_id,
                    "reason": "linked_workspace_alias_has_nonzero_balance",
                })
            else:
                eligible_alias_ids.add(telegram_id)
                # billing_db.merge_user_balance_records uses this reference for the transfer.
                transfer_ref = str(uuid5(NAMESPACE_URL, f"astrabot:balance-merge:{telegram_id}->{account_id}"))
                transfer_accounts[transfer_ref] = (telegram_id, account_id)
    linked_workspace_aliases.sort(
        key=lambda item: (item["account_id"], item["telegram_user_id"])
    )
    if not set(period_ids).issubset(set(history_ids)):
        blockers.append({"reason": "reporting_period_ledger_missing_from_owner_history"})
    blockers.extend([

        {"ledger_id": row[0], "reason": "invalid_ledger_owner_in_reporting_period"}
        for row in period_rows
        if type(row[1]) is not int or row[1] <= 0
    ])
    tbank_required = False
    bonus_required = False
    seen_owner_timestamps = set()
    refund_rows = []
    refund_reason_to_charge_reason = {
        refund_reason: charge_reason
        for charge_reason, refund_reason in _GENERATION_REFUND_REASONS.items()
    }

    for ledger_id, owner_id, delta, reason, ref_id, meta, created_at in rows:
        if type(owner_id) is not int or owner_id <= 0 or type(delta) is not int or delta == 0:
            blockers.append({"ledger_id": ledger_id, "reason": "invalid_ledger_row"})
            continue
        if (not isinstance(created_at, datetime) or created_at.tzinfo is None
                or created_at.utcoffset() is None):
            blockers.append({"ledger_id": ledger_id, "reason": "invalid_ledger_timestamp"})
            continue
        owners.add(owner_id)
        timestamp_key = (owner_id, created_at)
        if timestamp_key in seen_owner_timestamps:
            blockers.append({"ledger_id": ledger_id, "reason": "ambiguous_same_owner_timestamp"})
            continue
        seen_owner_timestamps.add(timestamp_key)
        metadata = meta if isinstance(meta, dict) else {}
        normalized_reason = str(reason or "").strip()

        if normalized_reason == "yookassa_topup" and delta > 0:
            payment_id = metadata.get("payment_id")
            if not isinstance(payment_id, str) or not payment_id.strip():
                blockers.append({"ledger_id": ledger_id, "reason": "yookassa_payment_reference_missing"})
            else:
                normalized_payment_id = payment_id.strip()
                if normalized_payment_id in payment_ids:
                    blockers.append({
                        "ledger_id": ledger_id,
                        "reason": "duplicate_yookassa_payment_reference",
                    })
                else:
                    payment_ids.add(normalized_payment_id)
            continue

        if normalized_reason in _TBANK_REASONS and delta > 0:
            tbank_required = True
            continue

        if normalized_reason in _GENERATION_REFUND_REASONS and delta < 0:
            charge_ref = str(ref_id or "").strip()
            if not charge_ref:
                charge_ref = str(metadata.get("ref_tag") or "").strip()
            if not charge_ref:
                blockers.append({"ledger_id": ledger_id, "reason": "generation_charge_reference_missing"})
                continue
            if charge_ref in charge_refs:
                blockers.append({"ledger_id": ledger_id, "reason": "duplicate_generation_charge_reference"})
                continue
            charge_refs[charge_ref] = normalized_reason
            continue

        if normalized_reason in _REFUND_REASONS and delta > 0:
            refund_rows.append({
                "ledger_id": ledger_id,
                "charge_ref": str(ref_id or metadata.get("ref_tag") or "").strip(),
                "refund_reason": normalized_reason,
            })
            continue

        if delta > 0:
            bonus_required = True
            blockers.append({"ledger_id": ledger_id, "reason": "unclassified_positive_credit"})
        else:
            blockers.append({"ledger_id": ledger_id, "reason": "unclassified_token_debit"})

    for alias_id in sorted(eligible_alias_ids):
        alias_event_count = sum(1 for row in rows if row[1] == alias_id)
        if alias_event_count:
            blockers.append({
                "telegram_user_id": alias_id,
                "alias_history_event_count": alias_event_count,
                "reason": "linked_workspace_alias_history_requires_canonical_fifo_replay",
            })

    for refund in refund_rows:
        expected_charge_reason = refund_reason_to_charge_reason.get(refund["refund_reason"])
        if (not refund["charge_ref"] or
                charge_refs.get(refund["charge_ref"]) != expected_charge_reason):
            blockers.append({
                "ledger_id": refund["ledger_id"],
                "charge_ref": refund["charge_ref"] or None,
                "reason": "unlinked_or_mismatched_generation_token_refund",
            })

    generations = []
    if charge_refs:
        with staging.transaction():
            with staging.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '5s'")
                cursor.execute(
                    """
                    SELECT evidence.provider_task_id, evidence.model, evidence.charge_ref,
                           evidence.charge_reason, ARRAY (
                               SELECT latest.status
                                 FROM nabex_analytics.provider_generation_status_events latest
                                WHERE latest.provider = evidence.provider
                                  AND latest.provider_task_id = evidence.provider_task_id
                                ORDER BY latest.observed_at DESC
                                FETCH FIRST 1 ROW WITH TIES
                           ) AS latest_statuses
                      FROM nabex_analytics.provider_generation_evidence evidence
                     WHERE evidence.charge_ref = ANY(%s::text[])
                    """,
                    (list(charge_refs),),
                )
                evidence_rows = cursor.fetchall()

        evidence_by_ref = {}
        for task_id, model, charge_ref, charge_reason, statuses in evidence_rows:
            if charge_ref in evidence_by_ref:
                blockers.append({"charge_ref": charge_ref, "reason": "duplicate_provider_evidence"})
                continue
            normalized_statuses = set(statuses or [])
            status = next(iter(normalized_statuses)) if len(normalized_statuses) == 1 else "unknown"
            evidence_by_ref[charge_ref] = {
                "generation_ref": task_id,
                "model": model,
                "charge_ref": charge_ref,
                "charge_reason": charge_reason,
                "status": status,
            }

        for charge_ref, reason in charge_refs.items():
            evidence = evidence_by_ref.get(charge_ref)
            if evidence is None:
                blockers.append({"charge_ref": charge_ref, "reason": "provider_task_evidence_missing"})
                continue
            if evidence["charge_reason"] != reason:
                blockers.append({"charge_ref": charge_ref, "reason": "provider_charge_reason_mismatch"})
                continue
            if evidence["status"] not in _TERMINAL_STATUSES:
                blockers.append({"charge_ref": charge_ref, "reason": "provider_status_unconfirmed"})
                continue
            if evidence["status"] in {"failed", "cancelled", "canceled"}:
                blockers.append({
                    "charge_ref": charge_ref,
                    "reason": "provider_failure_requires_linked_token_refund_reconciliation",
                })
                continue
            generations.append(evidence)

    if tbank_required:
        blockers.append({"reason": "tbank_settlement_manifest_required"})
    if bonus_required:
        blockers.append({"reason": "independent_bonus_grant_manifest_required"})

    return {
        "period_start": start,
        "period_end_exclusive": end,
        "period_ledger_event_count": len(period_rows),
        "history_ledger_event_count": len(rows),
        "ledger_event_count": len(rows),
        "billing_owner_count": len(owners),
        "linked_workspace_alias_count": len(linked_workspace_aliases),
        "linked_workspace_aliases": linked_workspace_aliases,
        "linked_workspace_alias_history_enumerated_count": sum(
            1 for item in linked_workspace_aliases
            if not any(blocker.get("account_id") == item["account_id"]
                       and blocker.get("telegram_user_id") == item["telegram_user_id"]
                       for blocker in blockers)
        ),
        "linked_workspace_alias_history_event_count": sum(
            1 for row in rows if row[1] in eligible_alias_ids
        ),
        "linked_balance_transfer_evidence": _observe_balance_transfers(rows, transfer_accounts),
        "payment_ids": sorted(payment_ids),
        "generation_entries": sorted(generations, key=lambda row: row["charge_ref"]),
        "discovered_generation_charge_count": len(charge_refs),
        "tbank_manifest_required": tbank_required,
        "bonus_manifest_required": bonus_required,
        "blockers": blockers,
        "is_discovery_complete": not blockers,
        "note": (
            "Discovery starts from owners active in the requested period and "
            "enumerates their full available ledger history for FIFO inputs. "
            "It includes eligible zero-balance Telegram alias histories, but does not "
            "prove source manifest authenticity or external provider exports; all blockers "
            "must be resolved separately."
        ),
    }


def _observe_balance_transfers(rows, transfer_accounts):
    """Describe visible entries for each expected transfer reference."""
    entries_by_ref = {ref: [] for ref in transfer_accounts}
    for ledger_id, owner_id, delta, _, ref, _, _ in rows:
        if ref in entries_by_ref:
            entries_by_ref[ref].append((ledger_id, owner_id, delta))

    evidence = []
    for ref, (telegram_id, account_id) in sorted(transfer_accounts.items()):
        entries = entries_by_ref[ref]
        delta_by_owner = {owner_id: delta for _, owner_id, delta in entries}
        debit = delta_by_owner.get(telegram_id)
        credit = delta_by_owner.get(account_id)
        ledger_ids = sorted(ledger_id for ledger_id, _, _ in entries)
        status = "no_entries"
        if entries:
            status = "inconsistent_entries"
            if (len(entries) == 2 and len(set(ledger_ids)) == 2
                    and type(debit) is int and debit < 0
                    and type(credit) is int and credit == -debit):
                status = "observed_pair"
        evidence.append({
            "telegram_user_id": telegram_id,
            "account_id": account_id,
            "ref_id": ref,
            "ledger_ids": ledger_ids,
            "status": status,
        })
    return evidence


def _aware_timestamp(value, field):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value
