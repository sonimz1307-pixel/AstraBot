"""OAuth resource server; external authorization server required."""
import os
import hashlib
import hmac
import logging
from datetime import date, timedelta
from urllib.parse import urlsplit
import anyio
import jwt
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from analytics.mcp_server import query

SCOPE = "analytics:read"
MCP_RESOURCE_PATH = "/mcp"
MCP_DATABASE_ROLE = "nabex_analytics_mcp"  # NOLOGIN permission role on Timeweb; legacy login on Render staging
MCP_RUNTIME_LOGIN_ROLE_ENV = "NABEX_ANALYTICS_MCP_LOGIN_ROLE"
MCP_METRICS_DSN_ENV = "NABEX_ANALYTICS_MCP_DSN"
MCP_BUDGET_DSN_ENV = "NABEX_ANALYTICS_MCP_BUDGET_DSN"
logger = logging.getLogger(__name__)

class VerifiedAccessToken(AccessToken):
    subject: str


def _subject_fingerprint(subject, secret):
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("Verified OAuth subject required")
    return hmac.new(_validate_subject_hmac_key(secret), subject.encode("utf-8"), hashlib.sha256).digest()


def _validate_subject_hmac_key(secret):
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("NABEX_ANALYTICS_SUBJECT_HMAC_KEY must contain at least 32 UTF-8 bytes")
    return secret


def _required_environment_value(name):
    value = os.environ[name]
    if not value.strip():
        raise ValueError(f"{name} must be non-empty")
    return value


def _mcp_database_connection(dsn_environment=MCP_METRICS_DSN_ENV):
    """Connect with the narrow runtime login, then assume the NOLOGIN permission role."""
    import psycopg

    runtime_login_role = (
        _required_environment_value(MCP_RUNTIME_LOGIN_ROLE_ENV)
        if MCP_RUNTIME_LOGIN_ROLE_ENV in os.environ
        else MCP_DATABASE_ROLE
    )
    conn = psycopg.connect(_required_environment_value(dsn_environment), connect_timeout=5)
    try:
        if conn.info.user != runtime_login_role:
            raise RuntimeError("Analytics MCP DSN must use the dedicated login role (runtime login)")
        if runtime_login_role != MCP_DATABASE_ROLE:
            # SET ROLE is session-scoped. Commit it before the read-only verification
            # transaction so the effective permission role remains active for the
            # subsequent metric read or SECURITY DEFINER budget-function call.
            conn.execute("SET ROLE " + MCP_DATABASE_ROLE)
            conn.commit()
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            role = conn.execute(
                """
                SELECT session_user = %s
                       AND current_user = %s
                       AND login.rolcanlogin
                       AND NOT (login.rolsuper OR login.rolbypassrls OR login.rolinherit
                                OR login.rolcreatedb OR login.rolcreaterole OR login.rolreplication)
                       AND NOT (permission.rolsuper OR permission.rolbypassrls
                                OR permission.rolinherit OR permission.rolcreatedb
                                OR permission.rolcreaterole OR permission.rolreplication)
                       AND (login.oid = permission.oid OR NOT permission.rolcanlogin)
                       AND (
                           login.oid = permission.oid
                           OR NOT has_schema_privilege(login.oid, 'nabex_analytics', 'USAGE')
                       )
                       AND NOT EXISTS (
                           SELECT 1 FROM pg_catalog.pg_auth_members m
                            WHERE m.member = login.oid
                              AND m.roleid <> permission.oid
                       )
                       AND (
                           login.oid = permission.oid
                           OR EXISTS (
                               SELECT 1 FROM pg_catalog.pg_auth_members m
                                WHERE m.member = login.oid
                                  AND m.roleid = permission.oid
                                  AND NOT m.admin_option
                           )
                       )
                       AND NOT EXISTS (
                           SELECT 1 FROM pg_catalog.pg_auth_members m
                            WHERE m.member = permission.oid
                       )
                       AND NOT EXISTS (
                           SELECT 1 FROM pg_catalog.pg_auth_members m
                            WHERE m.roleid = permission.oid
                              AND m.member <> login.oid
                       )
                  FROM pg_catalog.pg_roles login
                  CROSS JOIN pg_catalog.pg_roles permission
                 WHERE login.rolname = %s
                   AND permission.rolname = %s
                """,
                (runtime_login_role, MCP_DATABASE_ROLE,
                 runtime_login_role, MCP_DATABASE_ROLE),
            ).fetchone()
        if role != (True,):
            raise RuntimeError("Analytics MCP database role has an unexpected identity or privileges")
    except BaseException:
        conn.close()
        raise
    return conn


def _read_with_mcp_role(metric, start=None, end=None):
    return query(metric, start, end, connect=_mcp_database_connection)


def consume_persistent_query_budget(subject, metric, start=None, end=None, *, connect=None):
    """Atomically consume the PostgreSQL budget; fail closed on any DB error."""
    fingerprint = _subject_fingerprint(
        subject, _required_environment_value("NABEX_ANALYTICS_SUBJECT_HMAC_KEY").encode("utf-8")
    )
    try:
        if connect is None:
            dsn_environment = (
                MCP_BUDGET_DSN_ENV if MCP_BUDGET_DSN_ENV in os.environ else MCP_METRICS_DSN_ENV
            )
            connection = _mcp_database_connection(dsn_environment)
        else:
            connection = connect()
        with connection as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT nabex_analytics.consume_query_budget(%s, %s, %s, %s)",
                    (fingerprint, metric, start, end),
                )
                row = cur.fetchone()
                return bool(row and row[0])
    except Exception:
        raise RuntimeError("Analytics query budget unavailable") from None


def _validated_period(start, end):
    try:
        start_date, end_date = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise ValueError("Dates must use YYYY-MM-DD") from None
    if not timedelta(0) < end_date - start_date <= timedelta(days=31):
        raise ValueError("Period must be 1–31 days; end exclusive")
    return start_date, end_date

def https_url(value):
    p = urlsplit(value)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.fragment:
        raise ValueError("HTTPS URL required")
    return value

class Verifier(TokenVerifier):
    def __init__(self, issuer, resource, jwks_url, allowed_client_ids, required_role, allowed_org_ids):
        self.issuer = https_url(issuer)
        self.resource = https_url(resource)
        if not isinstance(allowed_client_ids, (set, frozenset)) or not allowed_client_ids:
            raise ValueError("At least one explicitly allowed OAuth client ID is required")
        if any(not isinstance(client, str) or not client.strip() for client in allowed_client_ids):
            raise ValueError("OAuth client IDs must be non-empty strings")
        self.allowed_client_ids = frozenset(allowed_client_ids)
        if not isinstance(required_role, str) or not required_role.strip():
            raise ValueError("An explicit administrative role is required")
        self.required_role = required_role
        if not isinstance(allowed_org_ids, (set, frozenset)) or not allowed_org_ids:
            raise ValueError("At least one explicitly allowed NABEX organization ID is required")
        if any(not isinstance(org_id, str) or not org_id.strip() for org_id in allowed_org_ids):
            raise ValueError("Allowed organization IDs must be non-empty strings")
        self.allowed_org_ids = frozenset(allowed_org_ids)
        self.keys = jwt.PyJWKClient(https_url(jwks_url), timeout=5)

    def decode(self, token):
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"],
                            issuer=self.issuer, audience=self.resource,
                            options={"require": ["exp", "iss", "aud", "sub"]})
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            return None
        scopes = claims.get("scope", "")
        if not isinstance(scopes, str) or SCOPE not in scopes.split():
            return None
        client = claims.get("client_id") or claims.get("azp")
        if not isinstance(client, str) or client not in self.allowed_client_ids:
            return None
        if claims.get("sub_profile") == "ai_agent":
            return None
        org_id = claims.get("org_id")
        if not isinstance(org_id, str) or org_id not in self.allowed_org_ids:
            return None
        roles = claims.get("roles")
        if (not isinstance(roles, list)
                or any(not isinstance(role, str) for role in roles)
                or self.required_role not in roles):
            if os.environ.get("NABEX_MCP_LOG_ROLE_DENIALS") == "true":
                logger.warning("Analytics MCP OAuth denied: required administrative role missing")
            return None
        return VerifiedAccessToken(token=token, client_id=client,
                                   scopes=scopes.split(), expires_at=int(claims["exp"]),
                                   subject=subject)

    async def verify_token(self, token):
        if len(token) > 16384:
            return None
        try:
            return await anyio.to_thread.run_sync(self.decode, token)
        except Exception:
            return None

MINIMUM_COHORT_SIZE = 5

COHORT_COUNT_FIELDS = {
    "payments": "ledger_entries",
    "free_usage": "completed_free_events",
    "payment_reconciliation": "unique_payment_keys",
    "token_refunds": "refund_entries",
    "provider_estimates": "charge_entries",
    "paid_generations": "charge_events",
    "provider_evidence": "task_count",
    "provider_usage": "task_count",
    "cash_refunds": "succeeded_refund_count",
    "revenue": "ledger_entries",
    "tbank_receipts": "payment_count",
}

COHORT_REQUIRED_AMOUNT_FIELDS = {
    "payment_reconciliation": {
        "deduplicated_recorded_rub": ("priced_payment_keys", "priced_distinct_customers"),
    },
    "provider_estimates": {
        "estimated_provider_usd": ("priced_entries", "priced_distinct_customers"),
    },
    "revenue": {
        "recorded_rub": ("recorded_amount_entries", "recorded_distinct_customers"),
        "estimated_rub": ("estimated_amount_entries", "estimated_distinct_customers"),
    },
}

COHORT_SUBGROUP_COUNT_FIELDS = {
    # Visible sub-counts are released only when their own supporting cohort is k>=5.
    "payment_reconciliation": {
        "duplicate_rows": "duplicate_distinct_customers",
        "conflicting_amount_keys": "conflicting_amount_distinct_customers",
        "priced_payment_keys": "priced_distinct_customers",
        "unresolved_amount_keys": "unresolved_amount_distinct_customers",
    },
    "provider_estimates": {"priced_entries": "priced_distinct_customers"},
    "revenue": {
        "recorded_amount_entries": "recorded_distinct_customers",
        "estimated_amount_entries": "estimated_distinct_customers",
        "unknown_amount_entries": "unknown_amount_distinct_customers",
    },
}

def suppress_small_cohorts(metric, rows):
    """Fail closed unless event volume and distinct-customer cohort both meet k=5.

    Each exposed metric must map to an aggregate SQL view that supplies
    distinct_customers; missing or invalid counts suppress the row. Financial
    amount fields also require enough events and distinct customers in the amount's subgroup.
    """
    def meets_threshold(count):
        return type(count) is int and count >= MINIMUM_COHORT_SIZE
    count_field = COHORT_COUNT_FIELDS.get(metric)
    if count_field is None:
        # New metrics must be explicitly reviewed and mapped before exposure.
        # Unknown metrics fail closed instead of bypassing small-cohort controls.
        return []
    # Provider evidence is additionally grouped by status. Suppress the whole
    # day/provider/model cohort if any status bucket is small, avoiding
    # disclosure by subtracting a visible status count from the cohort total.
    if metric == "provider_evidence":
        cohorts = {}
        for row in rows:
            key = (row.get("day_msk"), row.get("provider"), row.get("model"))
            cohorts.setdefault(key, []).append(row)
        return [
            row
            for cohort in cohorts.values()
            if all(meets_threshold(item.get("distinct_customers"))
                   and meets_threshold(item.get(count_field)) for item in cohort)
            for row in cohort
        ]
    required_counts = COHORT_REQUIRED_AMOUNT_FIELDS.get(metric, {})
    subgroup_counts = COHORT_SUBGROUP_COUNT_FIELDS.get(metric, {})
    internal_fields = (
        {customer_field for _, customer_field in required_counts.values()}
        | set(subgroup_counts.values())
    )
    visible = []
    for row in rows:
        if not (meets_threshold(row.get(count_field))
                and meets_threshold(row.get("distinct_customers"))):
            continue
        if any(row.get(amount_field) is not None
               and not all(meets_threshold(row.get(field)) for field in supporting_fields)
               for amount_field, supporting_fields in required_counts.items()):
            continue
        suppressed_subgroups = set()
        for subgroup_count_field, customer_field in subgroup_counts.items():
            subgroup_count = row.get(subgroup_count_field)
            subgroup_customers = row.get(customer_field)
            if type(subgroup_count) is not int or subgroup_count < 0:
                suppressed_subgroups.add(subgroup_count_field)
            elif subgroup_count > 0 and (
                subgroup_count < MINIMUM_COHORT_SIZE
                or not meets_threshold(subgroup_customers)
            ):
                suppressed_subgroups.add(subgroup_count_field)
        visible.append({
            key: value for key, value in row.items()
            if key not in internal_fields and key not in suppressed_subgroups
        })
    return visible

def suppress_small_client_totals(rows):
    """Return only the total; component counts can disclose small complements."""
    safe_rows = []
    for row in rows:
        total = row.get("unique_clients")
        if type(total) is int and total >= MINIMUM_COHORT_SIZE:
            safe_rows.append({"unique_clients": total})
        else:
            safe_rows.append({})
    return safe_rows

class _AnalyticsMCP(FastMCP):
    def streamable_http_app(self):
        app = super().streamable_http_app()
        # The SDK's generated route can normalize a bare issuer by adding a slash.
        # Serve the exact discovery identifier while keeping the SDK's auth challenge.
        for index, route in enumerate(app.routes):
            if getattr(route, "name", None) == "nabex_protected_resource_metadata":
                app.routes.insert(0, app.routes.pop(index))
                break
        return app


def build_server(issuer, resource, verifier, *, reader=_read_with_mcp_role, budget_consumer=consume_persistent_query_budget):
    resource_url = urlsplit(https_url(resource))
    if resource_url.path != MCP_RESOURCE_PATH or resource_url.query:
        raise ValueError("NABEX_OAUTH_RESOURCE must use the exact /mcp path with no query")
    server = _AnalyticsMCP("NABEX Analytics", stateless_http=True, json_response=True,
                     host="0.0.0.0", streamable_http_path=MCP_RESOURCE_PATH,
                     transport_security=TransportSecuritySettings(
                         enable_dns_rebinding_protection=True,
                         allowed_hosts=[resource_url.netloc],
                         allowed_origins=["https://" + resource_url.netloc]),
                     token_verifier=verifier,
                     auth=AuthSettings(issuer_url=https_url(issuer),
                                       resource_server_url=https_url(resource),
                                       required_scopes=[SCOPE], validate_token_resource=False))
    metadata_path = "/.well-known/oauth-protected-resource" + MCP_RESOURCE_PATH

    @server.custom_route(
        metadata_path, methods=["GET"], name="nabex_protected_resource_metadata", include_in_schema=False
    )
    async def protected_resource_metadata(request: Request) -> JSONResponse:
        """RFC 9728 metadata for this exact protected MCP resource."""
        return JSONResponse({
            "resource": resource,
            "authorization_servers": [https_url(issuer)],
            "bearer_methods_supported": ["header"],
            "scopes_supported": [SCOPE],
        }, headers={"Cache-Control": "public, max-age=300"})

    @server.custom_route("/healthz", methods=["GET"], include_in_schema=False)
    async def healthz(request: Request) -> JSONResponse:
        """Process liveness only; never query dependencies or expose secrets."""
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    @server.tool()
    async def get_clients() -> list[dict]:
        """Aggregate client counts; no personal identifiers."""
        access = get_access_token()
        if not isinstance(access, VerifiedAccessToken):
            raise PermissionError("Verified administrative identity required")
        if not await anyio.to_thread.run_sync(budget_consumer, access.subject, "clients"):
            raise PermissionError("Analytics query budget exceeded or snapshot already requested")
        rows = await anyio.to_thread.run_sync(reader, "clients")
        return suppress_small_client_totals(rows)
    @server.tool()
    async def get_metrics(metric: str, start: str, end: str) -> list[dict]:
        """Aggregate metrics, Moscow dates, end exclusive, maximum 31 days.

        tbank_receipts returns confirmed gross RUB receipts before refunds and fees.
        """
        access = get_access_token()
        if not isinstance(access, VerifiedAccessToken):
            raise PermissionError("Verified administrative identity required")
        start_date, end_date = _validated_period(start, end)
        if not await anyio.to_thread.run_sync(budget_consumer, access.subject, metric, start_date, end_date):
            raise PermissionError("Analytics query budget exceeded or period overlaps a recent request")
        rows = await anyio.to_thread.run_sync(reader, metric, start, end)
        return suppress_small_cohorts(metric, rows)
    return server

def main():
    _required_environment_value(MCP_METRICS_DSN_ENV)
    if MCP_BUDGET_DSN_ENV in os.environ:
        _required_environment_value(MCP_BUDGET_DSN_ENV)
    if MCP_RUNTIME_LOGIN_ROLE_ENV in os.environ:
        _required_environment_value(MCP_RUNTIME_LOGIN_ROLE_ENV)
    _validate_subject_hmac_key(
        _required_environment_value("NABEX_ANALYTICS_SUBJECT_HMAC_KEY").encode("utf-8")
    )
    issuer = os.environ["NABEX_OAUTH_ISSUER"]
    resource = os.environ["NABEX_OAUTH_RESOURCE"]
    allowed_clients = {
        item.strip()
        for item in os.environ["NABEX_OAUTH_ALLOWED_CLIENT_IDS"].split(",")
        if item.strip()
    }
    verifier = Verifier(issuer, resource, os.environ["NABEX_OAUTH_JWKS"],
                        allowed_client_ids=allowed_clients,
                        required_role=os.environ["NABEX_OAUTH_REQUIRED_ROLE"],
                        allowed_org_ids={item.strip() for item in os.environ["NABEX_OAUTH_ALLOWED_ORG_IDS"].split(",") if item.strip()})
    build_server(issuer, resource, verifier).run(transport="streamable-http")

if __name__ == "__main__":
    main()
