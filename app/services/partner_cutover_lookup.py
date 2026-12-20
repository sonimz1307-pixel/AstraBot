"""Read-only payment identity resolution for the cutover candidate."""
from uuid import UUID
from app.services.partner_cutover import reward_route


def resolve_payment(store, provider, source_id, cutoff):
    if provider not in {"tbank", "yookassa"} or not isinstance(source_id, str) or not source_id or source_id.strip() != source_id:
        return {"route": "review"}
    if provider == "tbank":
        table = "nabex_tbank_orders"
        fields = "id,bank_payment_id,applied_at,state"
        key, value = "bank_payment_id", source_id
        alternate = None
        if source_id.startswith("tb-"):
            try:
                value = str(UUID(source_id[3:]))
            except ValueError:
                return {"route": "review"}
            key = "id"
        else:
            try:
                alternate = str(UUID(source_id))
            except ValueError:
                pass
    else:
        table, fields = "yookassa_payment_intents", "payment_id,applied_at,state"
        key, value = "payment_id", source_id
    rows = store.table(table).select(fields).eq(key, value).limit(2).execute().data
    if provider == "tbank" and alternate is not None:
        other = store.table(table).select(fields).eq("id", alternate).limit(2).execute().data
        if not isinstance(rows, list) or not isinstance(other, list) or len(rows) > 1 or len(other) > 1:
            return {"route": "review"}
        rows = list({str(row["id"]): row for row in rows + other}.values())
    if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("state") != "applied":
        return {"route": "review"}
    row = rows[0]
    canonical = row.get("bank_payment_id" if provider == "tbank" else "payment_id")
    if canonical is None or not str(canonical).strip():
        return {"route": "review"}
    return {"route": reward_route(row.get("applied_at"), cutoff),
            "payment_id": str(canonical)}
