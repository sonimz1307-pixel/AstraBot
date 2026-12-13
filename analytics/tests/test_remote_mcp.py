import os
import time
from datetime import date
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from analytics.remote_mcp import Verifier, build_server

ISSUER = "https://auth.example.test/"
RESOURCE = "https://analytics.example.test/mcp"

class RemoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.verifier = Verifier(ISSUER, RESOURCE, ISSUER.rstrip("/") + "/jwks",
                                 allowed_client_ids={"nabex-test-client", "https://chatgpt.com/oauth/client.json"},
                                 required_role="nabex_admin", allowed_org_ids={"org_nabex"})
        self.verifier.keys = Mock()
        self.verifier.keys.get_signing_key_from_jwt.return_value = SimpleNamespace(key=self.key.public_key())

    def token(self, **changes):
        claims = dict(iss=ISSUER, aud=RESOURCE, sub="test-user", client_id="nabex-test-client",
                      exp=int(time.time())+300, scope="analytics:read", roles=["nabex_admin"], org_id="org_nabex")
        claims.update(changes)
        return jwt.encode(claims, self.key, algorithm="RS256")

    def test_verified_access_token_carries_subject_for_budget_identity(self):
        access = self.verifier.decode(self.token(sub="admin-subject-42"))
        self.assertEqual(access.subject, "admin-subject-42")

    def test_mcp_database_connection_requires_dedicated_role_dsn(self):
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import _mcp_database_connection
        with patch.dict(os.environ, {"NABEX_ANALYTICS_DSN": "postgresql://admin@localhost/db"}, clear=True):
            with self.assertRaises(KeyError):
                _mcp_database_connection()

    def test_mcp_database_connection_rejects_non_dedicated_login(self):
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import _mcp_database_connection

        conn = Mock()
        conn.info.user = "postgres"
        with patch.dict(os.environ, {"NABEX_ANALYTICS_MCP_DSN": "dbname=fixture"}), patch(
            "psycopg.connect", return_value=conn
        ):
            with self.assertRaisesRegex(RuntimeError, "runtime login"):
                _mcp_database_connection()
        conn.execute.assert_not_called()
        conn.close.assert_called_once()

    def test_mcp_database_connection_verifies_effective_role_and_closes_on_denial(self):
        from contextlib import nullcontext
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import _mcp_database_connection

        for role in ((True,), (False,), None):
            with self.subTest(role=role):
                conn = Mock()
                conn.info.user = "nabex_analytics_mcp"
                conn.transaction.return_value = nullcontext()
                conn.execute.return_value.fetchone.return_value = role
                with patch.dict(os.environ, {"NABEX_ANALYTICS_MCP_DSN": "dbname=fixture"}), patch(
                    "psycopg.connect", return_value=conn
                ):
                    if role == (True,):
                        self.assertIs(_mcp_database_connection(), conn)
                        conn.close.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "unexpected identity or privileges"):
                            _mcp_database_connection()
                        conn.close.assert_called_once()
                self.assertEqual(conn.execute.call_args_list[0].args, ("SET TRANSACTION READ ONLY",))
                self.assertEqual(
                    conn.execute.call_args_list[1].args[1],
                    ("nabex_analytics_mcp", "nabex_analytics_mcp",
                     "nabex_analytics_mcp", "nabex_analytics_mcp"),
                )

    def test_runtime_login_assumes_the_separate_nologin_permission_role(self):
        from contextlib import nullcontext
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import _mcp_database_connection

        conn = Mock()
        conn.info.user = "nabex_analytics_runtime"
        conn.transaction.return_value = nullcontext()
        conn.execute.return_value.fetchone.return_value = (True,)
        config = {
            "NABEX_ANALYTICS_MCP_DSN": "dbname=staging",
            "NABEX_ANALYTICS_MCP_LOGIN_ROLE": "nabex_analytics_runtime",
        }
        with patch.dict(os.environ, config, clear=True), patch(
            "psycopg.connect", return_value=conn
        ):
            self.assertIs(_mcp_database_connection(), conn)

        self.assertEqual(conn.execute.call_args_list[0].args, ("SET ROLE nabex_analytics_mcp",))
        conn.commit.assert_called_once()
        self.assertEqual(conn.execute.call_args_list[1].args, ("SET TRANSACTION READ ONLY",))
        self.assertEqual(
            conn.execute.call_args_list[2].args[1],
            ("nabex_analytics_runtime", "nabex_analytics_mcp",
             "nabex_analytics_runtime", "nabex_analytics_mcp"),
        )
        permission_check = conn.execute.call_args_list[2].args[0]
        self.assertIn("m.roleid = permission.oid", permission_check)
        self.assertIn("m.member <> login.oid", permission_check)
        conn.close.assert_not_called()

    def test_runtime_login_is_closed_when_the_permission_role_check_fails(self):
        from contextlib import nullcontext
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import _mcp_database_connection

        conn = Mock()
        conn.info.user = "nabex_analytics_runtime"
        conn.transaction.return_value = nullcontext()
        conn.execute.return_value.fetchone.return_value = (False,)
        config = {
            "NABEX_ANALYTICS_MCP_DSN": "dbname=staging",
            "NABEX_ANALYTICS_MCP_LOGIN_ROLE": "nabex_analytics_runtime",
        }
        with patch.dict(os.environ, config, clear=True), patch(
            "psycopg.connect", return_value=conn
        ):
            with self.assertRaisesRegex(RuntimeError, "unexpected identity or privileges"):
                _mcp_database_connection()
        conn.close.assert_called_once()

    def test_budget_and_metrics_can_use_separate_databases(self):
        from analytics import remote_mcp

        metrics_conn = Mock()
        budget_conn = MagicMock()
        budget_conn.__enter__.return_value = budget_conn
        cursor = budget_conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (True,)
        config = {
            "NABEX_ANALYTICS_MCP_DSN": "dbname=metrics",
            "NABEX_ANALYTICS_MCP_BUDGET_DSN": "dbname=budget",
            "NABEX_ANALYTICS_SUBJECT_HMAC_KEY": "x" * 32,
        }

        def open_database(dsn_environment=remote_mcp.MCP_METRICS_DSN_ENV):
            return {"dbname=metrics": metrics_conn, "dbname=budget": budget_conn}[os.environ[dsn_environment]]

        with patch.dict(os.environ, config, clear=True), patch.object(
            remote_mcp, "_mcp_database_connection", side_effect=open_database,
        ) as connect, patch.object(remote_mcp, "query") as query:
            self.assertTrue(remote_mcp.consume_persistent_query_budget("subject", "clients"))
            connect.assert_called_once_with(remote_mcp.MCP_BUDGET_DSN_ENV)
            cursor.execute.assert_called_once()
            self.assertIn("consume_query_budget", cursor.execute.call_args.args[0])
            metrics_conn.cursor.assert_not_called()

            remote_mcp._read_with_mcp_role("clients")
            query.assert_called_once_with("clients", None, None, connect=connect)
            self.assertIs(query.call_args.kwargs["connect"](), metrics_conn)
            connect.assert_called_with()

    def test_budget_connection_failure_never_retries_with_another_database(self):
        from analytics import remote_mcp

        config = {
            "NABEX_ANALYTICS_MCP_DSN": "dbname=metrics",
            "NABEX_ANALYTICS_SUBJECT_HMAC_KEY": "x" * 32,
        }
        for separate_dsn in (None, "dbname=offline"):
            with self.subTest(separate_dsn=separate_dsn):
                settings = config.copy()
                expected_dsn_environment = remote_mcp.MCP_METRICS_DSN_ENV
                if separate_dsn is not None:
                    expected_dsn_environment = remote_mcp.MCP_BUDGET_DSN_ENV
                    settings[expected_dsn_environment] = separate_dsn
                with patch.dict(os.environ, settings, clear=True), patch.object(
                    remote_mcp, "_mcp_database_connection", side_effect=OSError("connection failed"),
                ) as connect:
                    with self.assertRaisesRegex(RuntimeError, "^Analytics query budget unavailable$"):
                        remote_mcp.consume_persistent_query_budget("subject", "clients")
                    connect.assert_called_once_with(expected_dsn_environment)

    def test_startup_checks_database_and_hmac_configuration_before_running_server(self):
        import os
        from unittest.mock import patch
        from analytics.remote_mcp import main

        config = {
            "NABEX_OAUTH_ISSUER": ISSUER,
            "NABEX_OAUTH_RESOURCE": RESOURCE,
            "NABEX_OAUTH_JWKS": ISSUER + "jwks",
            "NABEX_OAUTH_ALLOWED_CLIENT_IDS": "nabex-test-client",
            "NABEX_OAUTH_REQUIRED_ROLE": "nabex_admin",
            "NABEX_OAUTH_ALLOWED_ORG_IDS": "org_nabex",
            "NABEX_ANALYTICS_MCP_DSN": "postgresql://nabex_analytics_runtime@localhost/db",
            "NABEX_ANALYTICS_MCP_LOGIN_ROLE": "nabex_analytics_runtime",
            "NABEX_ANALYTICS_SUBJECT_HMAC_KEY": "é" * 16,
        }
        cases = (
            ("NABEX_ANALYTICS_MCP_DSN", None, KeyError),
            ("NABEX_ANALYTICS_MCP_DSN", " ", ValueError),
            ("NABEX_ANALYTICS_MCP_LOGIN_ROLE", " ", ValueError),
            ("NABEX_ANALYTICS_SUBJECT_HMAC_KEY", None, KeyError),
            ("NABEX_ANALYTICS_SUBJECT_HMAC_KEY", " ", ValueError),
            ("NABEX_ANALYTICS_SUBJECT_HMAC_KEY", "é" * 15, ValueError),
        )
        with patch("analytics.remote_mcp.build_server") as build:
            for name, value, error in cases:
                with self.subTest(setting=name, error=error.__name__):
                    invalid = {**config, name: value}
                    if value is None:
                        del invalid[name]
                    with patch.dict(os.environ, invalid, clear=True):
                        with self.assertRaisesRegex(error, name):
                            main()
            build.assert_not_called()
            with patch.dict(os.environ, config, clear=True):
                main()
            build.return_value.run.assert_called_once_with(transport="streamable-http")

    def test_resource_url_must_match_the_served_mcp_path(self):
        for suffix in ("", "/", "/different", "/mcp/", "/mcp?unexpected=1"):
            with self.subTest(suffix=suffix):
                with self.assertRaisesRegex(ValueError, "NABEX_OAUTH_RESOURCE"):
                    build_server(ISSUER, "https://analytics.example.test" + suffix, self.verifier)

    def test_subject_fingerprint_is_hmac_and_requires_strong_secret(self):
        from analytics.remote_mcp import _subject_fingerprint
        first = _subject_fingerprint("admin-subject-42", b"x" * 32)
        second = _subject_fingerprint("admin-subject-42", b"x" * 32)
        different = _subject_fingerprint("admin-subject-43", b"x" * 32)
        self.assertEqual(len(first), 32)
        self.assertEqual(first, second)
        self.assertNotEqual(first, different)
        with self.assertRaises(ValueError):
            _subject_fingerprint("admin-subject-42", b"short")

    def test_date_period_is_validated_before_budget_or_reader(self):
        from analytics.remote_mcp import _validated_period
        self.assertEqual(_validated_period("2026-01-01", "2026-01-02")[0], date(2026,1,1))
        with self.assertRaises(ValueError):
            _validated_period("2026-01-01", "2026-02-02")

    def test_valid(self):
        self.assertIsNotNone(self.verifier.decode(self.token()))

    def test_expired(self):
        with self.assertRaises(jwt.ExpiredSignatureError):
            self.verifier.decode(self.token(exp=1))

    def test_audience(self):
        with self.assertRaises(jwt.InvalidAudienceError):
            self.verifier.decode(self.token(aud="other"))

    def test_issuer(self):
        with self.assertRaises(jwt.InvalidIssuerError):
            self.verifier.decode(self.token(iss="https://other.test/"))

    def test_missing_exp_is_rejected(self):
        claims = dict(iss=ISSUER, aud=RESOURCE, sub="test-user", scope="analytics:read")
        token = jwt.encode(claims, self.key, algorithm="RS256")
        with self.assertRaises(jwt.MissingRequiredClaimError):
            self.verifier.decode(token)

    def test_non_string_scope_is_rejected(self):
        token = self.token(scope=["analytics:read"])
        self.assertIsNone(self.verifier.decode(token))

    def test_wrong_signing_algorithm_is_rejected(self):
        token = jwt.encode(
            dict(iss=ISSUER, aud=RESOURCE, sub="test-user",
                 exp=int(time.time())+300, scope="analytics:read"),
            self.key,
            algorithm="RS512",
        )
        with self.assertRaises(jwt.InvalidAlgorithmError):
            self.verifier.decode(token)

    def test_missing_oauth_client_identifier_is_rejected(self):
        token = self.token()
        claims = jwt.decode(token, options={"verify_signature": False})
        claims.pop("sub", None)
        claims.pop("client_id", None)
        claims.pop("azp", None)
        claims.update(sub="user-without-client-id", exp=int(time.time()) + 300)
        token = jwt.encode(claims, self.key, algorithm="RS256")
        self.assertIsNone(self.verifier.decode(token))

    def test_azp_is_used_when_client_id_is_absent(self):
        token = self.token()
        claims = jwt.decode(token, options={"verify_signature": False})
        claims.pop("client_id", None)
        claims["azp"] = "https://chatgpt.com/oauth/client.json"
        token = jwt.encode(claims, self.key, algorithm="RS256")
        access = self.verifier.decode(token)
        self.assertEqual(access.client_id, "https://chatgpt.com/oauth/client.json")

    def test_whitespace_only_subject_is_rejected(self):
        token = self.token(sub="   ")
        self.assertIsNone(self.verifier.decode(token))

    def test_whitespace_only_client_identifier_is_rejected(self):
        token = self.token(client_id="   ")
        self.assertIsNone(self.verifier.decode(token))

    def test_unregistered_oauth_client_is_rejected_even_with_valid_scope(self):
        token = self.token(client_id="unapproved-third-party-client")
        self.assertIsNone(self.verifier.decode(token))

    def test_empty_oauth_client_allowlist_is_rejected_at_startup(self):
        with self.assertRaises(ValueError):
            Verifier(ISSUER, RESOURCE, ISSUER.rstrip("/") + "/jwks",
                     allowed_client_ids=set(), required_role="nabex_admin", allowed_org_ids={"org_nabex"})

    def test_missing_administrative_role_is_rejected(self):
        self.assertIsNone(self.verifier.decode(self.token(roles=[])))

    def test_non_admin_role_is_rejected(self):
        token = self.token(roles=["nabex_user"])
        with patch.dict(os.environ, {"NABEX_MCP_LOG_ROLE_DENIALS": ""}):
            with self.assertNoLogs("analytics.remote_mcp", level="WARNING"):
                self.assertIsNone(self.verifier.decode(token))
        with patch.dict(os.environ, {"NABEX_MCP_LOG_ROLE_DENIALS": "true"}):
            with self.assertLogs("analytics.remote_mcp", level="WARNING") as logs:
                self.assertIsNone(self.verifier.decode(token))
        self.assertEqual(logs.output, [
            "WARNING:analytics.remote_mcp:Analytics MCP OAuth denied: required administrative role missing",
        ])

    def test_required_administrative_role_is_accepted(self):
        access = self.verifier.decode(self.token(roles=["nabex_admin"]))
        self.assertEqual(access.client_id, "nabex-test-client")

    def test_missing_required_role_configuration_fails_startup(self):
        with self.assertRaises(ValueError):
            Verifier(ISSUER, RESOURCE, ISSUER.rstrip("/") + "/jwks",
                     allowed_client_ids={"nabex-test-client"}, required_role="", allowed_org_ids={"org_nabex"})

    def test_missing_organization_claim_is_rejected(self):
        self.assertIsNone(self.verifier.decode(self.token(org_id=None)))

    def test_unapproved_organization_is_rejected(self):
        self.assertIsNone(self.verifier.decode(self.token(org_id="org_other")))

    def test_agent_profile_token_is_rejected(self):
        self.assertIsNone(self.verifier.decode(self.token(sub_profile="ai_agent")))

    def test_empty_organization_allowlist_fails_startup(self):
        with self.assertRaises(ValueError):
            Verifier(ISSUER, RESOURCE, ISSUER.rstrip("/") + "/jwks",
                     allowed_client_ids={"nabex-test-client"}, required_role="nabex_admin",
                     allowed_org_ids=set())

    def test_empty_subject_is_rejected(self):
        token = self.token(sub="")
        self.assertIsNone(self.verifier.decode(token))

    def test_oversized_token_is_rejected_before_jwks_lookup(self):
        self.verifier.keys.get_signing_key_from_jwt.reset_mock()
        self.assertIsNone(__import__("asyncio").run(self.verifier.verify_token("x" * 16385)))
        self.verifier.keys.get_signing_key_from_jwt.assert_not_called()

    def test_scope(self):
        self.assertIsNone(self.verifier.decode(self.token(scope="other")))

    def test_protocol(self):
        reader = Mock(return_value=[{"unique_clients":3}])
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader, budget_consumer=Mock(return_value=True))
        headers = {"Accept":"application/json, text/event-stream",
                   "Authorization":"Bearer "+self.token(),
                   "MCP-Protocol-Version":"2025-03-26"}
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            def rpc(method, params=None, auth=True):
                body = {"jsonrpc":"2.0","id":1,"method":method,"params":params or {}}
                return client.post("/mcp",json=body,headers=headers if auth else {"Accept":headers["Accept"]})
            self.assertEqual(rpc("tools/list",auth=False).status_code,401)
            reader.assert_not_called()
            init = rpc("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1"}})
            self.assertEqual(init.status_code,200)
            self.assertIn("result",init.json())
            listed = rpc("tools/list").json()["result"]["tools"]
            self.assertEqual({t["name"] for t in listed},{"get_clients","get_metrics"})
            called = rpc("tools/call",{"name":"get_clients","arguments":{}})
            self.assertEqual(called.status_code,200)
            self.assertFalse(called.json()["result"].get("isError",False))
            reader.assert_called_once_with("clients")

    def test_budget_denial_prevents_analytics_reader(self):
        reader = Mock(return_value=[{"unique_clients": 100}])
        budget = Mock(return_value=False)
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader,
                              budget_consumer=budget)
        headers = {"Accept":"application/json, text/event-stream",
                   "Authorization":"Bearer "+self.token(sub="admin-subject"),
                   "MCP-Protocol-Version":"2025-03-26"}
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"initialize",
                "params":{"protocolVersion":"2025-03-26","capabilities":{},
                          "clientInfo":{"name":"test","version":"1"}}}, headers=headers)
            response = client.post("/mcp", json={"jsonrpc":"2.0","id":2,"method":"tools/call",
                "params":{"name":"get_clients","arguments":{}}}, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["result"].get("isError", False))
        budget.assert_called_once_with("admin-subject", "clients")
        reader.assert_not_called()

    def test_client_snapshot_hides_small_subcounts(self):
        from analytics.remote_mcp import suppress_small_client_totals
        rows = [{
            "unique_clients": 120,
            "telegram_users": 90,
            "site_accounts": 30,
            "linked_telegram_ids": 3,
        }]
        self.assertEqual(suppress_small_client_totals(rows), [{
            "unique_clients": 120,
        }])

    def test_client_snapshot_hides_missing_or_invalid_counts(self):
        from analytics.remote_mcp import suppress_small_client_totals
        self.assertEqual(suppress_small_client_totals([{
            "unique_clients": 4,
            "telegram_users": True,
            "site_accounts": None,
            "linked_telegram_ids": "6",
        }]), [{}])

    def test_unmapped_metric_fails_closed(self):
        from analytics.remote_mcp import suppress_small_cohorts
        sensitive_rows = [{"model": "new_metric", "count": 100, "customer_ids": ["x"]}]
        self.assertEqual(suppress_small_cohorts("future_metric", sensitive_rows), [])

    def test_all_financial_metrics_have_cohort_suppression_rules(self):
        from analytics.mcp_server import METRICS
        from analytics.remote_mcp import COHORT_COUNT_FIELDS
        # Date-based metrics use grouped-cohort suppression. The separate
        # client snapshot uses suppress_small_client_totals instead.
        from analytics.remote_mcp import suppress_small_client_totals
        self.assertEqual(set(METRICS), set(COHORT_COUNT_FIELDS))
        self.assertEqual(suppress_small_client_totals([{"unique_clients": 5}]),
                         [{"unique_clients": 5}])

    def test_small_metric_cohort_is_suppressed(self):
        reader = Mock(return_value=[
            {"model": "rare", "charge_events": 4, "distinct_customers": 5, "tokens_charged": 80},
            {"model": "common", "charge_events": 5, "distinct_customers": 5, "tokens_charged": 100},
        ])
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader, budget_consumer=Mock(return_value=True))
        headers = {"Accept":"application/json, text/event-stream",
                   "Authorization":"Bearer "+self.token(),
                   "MCP-Protocol-Version":"2025-03-26"}
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"initialize",
                "params":{"protocolVersion":"2025-03-26","capabilities":{},
                          "clientInfo":{"name":"test","version":"1"}}}, headers=headers)
            response = client.post("/mcp", json={"jsonrpc":"2.0","id":2,"method":"tools/call",
                "params":{"name":"get_metrics","arguments":{"metric":"paid_generations",
                    "start":"2026-01-01","end":"2026-01-02"}}}, headers=headers)
            self.assertEqual(response.status_code, 200)
            result = response.json()["result"]["structuredContent"]
            self.assertEqual(result, {"result":[{"model":"common","charge_events":5,"distinct_customers":5,"tokens_charged":100}]})

    def test_provider_usage_requires_minimum_task_and_customer_cohort(self):
        from analytics.remote_mcp import suppress_small_cohorts
        rows = [
            {"day_msk":"2026-01-01","provider":"kie","model":"veo3_lite",
             "resolution":"1080p","usage_unit":"kie_credit","task_count":7,
             "distinct_customers":7,"total_usage":245},
            {"day_msk":"2026-01-01","provider":"kie","model":"veo3_fast",
             "resolution":"1080p","usage_unit":"kie_credit","task_count":4,
             "distinct_customers":7,"total_usage":240},
        ]
        self.assertEqual(suppress_small_cohorts("provider_usage", rows), [rows[0]])

    def test_provider_evidence_suppresses_entire_cohort_if_any_status_bucket_is_small(self):
        from analytics.remote_mcp import suppress_small_cohorts
        rows = [
            {"day_msk":"2026-01-01","provider":"p","model":"m","status":"success","task_count":7,"distinct_customers":7},
            {"day_msk":"2026-01-01","provider":"p","model":"m","status":"failed","task_count":2,"distinct_customers":7},
            {"day_msk":"2026-01-01","provider":"p","model":"other","status":"success","task_count":5,"distinct_customers":5},
        ]
        result = suppress_small_cohorts("provider_evidence", rows)
        self.assertEqual(result, [rows[2]])

    def test_financial_amount_requires_enough_events_and_customers_in_its_subgroup(self):
        from analytics.remote_mcp import suppress_small_cohorts

        cases = (
            ("provider_estimates", "charge_entries", "estimated_provider_usd",
             "priced_entries", "priced_distinct_customers"),
            ("payment_reconciliation", "unique_payment_keys", "deduplicated_recorded_rub",
             "priced_payment_keys", "priced_distinct_customers"),
            ("revenue", "ledger_entries", "recorded_rub",
             "recorded_amount_entries", "recorded_distinct_customers"),
            ("revenue", "ledger_entries", "estimated_rub",
             "estimated_amount_entries", "estimated_distinct_customers"),
        )
        for metric, count_field, amount_field, amount_count_field, amount_customer_field in cases:
            with self.subTest(metric=metric, amount=amount_field):
                row = {count_field: 9, "distinct_customers": 8, amount_count_field: 5, amount_field: 20}
                self.assertEqual(suppress_small_cohorts(metric, [
                    row,
                    {**row, amount_customer_field: 1},
                    {**row, amount_count_field: 4, amount_customer_field: 5},
                    {**row, amount_customer_field: 5},
                    {**row, amount_field: None, amount_customer_field: 0},
                ]), [
                    row,
                    {key: value for key, value in {**row, amount_field: None}.items()
                     if key != amount_count_field},
                ])

    def test_revenue_requires_each_published_amount_to_meet_its_own_threshold(self):
        from analytics.remote_mcp import suppress_small_cohorts

        row = {
            "ledger_entries": 12, "distinct_customers": 9,
            "recorded_rub": 100, "recorded_amount_entries": 6, "recorded_distinct_customers": 5,
            "estimated_rub": 50, "estimated_amount_entries": 6, "estimated_distinct_customers": 4,
        }
        self.assertEqual(suppress_small_cohorts("revenue", [row]), [])

    def test_small_financial_subgroup_counts_are_hidden_without_five_customers(self):
        from analytics.remote_mcp import suppress_small_cohorts

        payment = {
            "unique_payment_keys": 12, "distinct_customers": 10,
            "duplicate_rows": 2, "duplicate_distinct_customers": 1,
            "conflicting_amount_keys": 0, "conflicting_amount_distinct_customers": 0,
            "priced_payment_keys": 6, "priced_distinct_customers": 5,
            "unresolved_amount_keys": 3, "unresolved_amount_distinct_customers": 2,
            "deduplicated_recorded_rub": None,
        }
        safe_payment = suppress_small_cohorts("payment_reconciliation", [payment])[0]
        self.assertNotIn("duplicate_rows", safe_payment)
        self.assertEqual(safe_payment["conflicting_amount_keys"], 0)
        self.assertEqual(safe_payment["priced_payment_keys"], 6)
        self.assertNotIn("unresolved_amount_keys", safe_payment)
        for field in (
            "duplicate_distinct_customers", "conflicting_amount_distinct_customers",
            "priced_distinct_customers", "unresolved_amount_distinct_customers",
        ):
            self.assertNotIn(field, safe_payment)

        revenue = {
            "ledger_entries": 12, "distinct_customers": 10,
            "recorded_amount_entries": 6, "recorded_distinct_customers": 5,
            "recorded_rub": 120, "estimated_amount_entries": 0,
            "estimated_distinct_customers": 0, "estimated_rub": None,
            "unknown_amount_entries": 2, "unknown_amount_distinct_customers": 1,
        }
        safe_revenue = suppress_small_cohorts("revenue", [revenue])[0]
        self.assertEqual(safe_revenue["recorded_amount_entries"], 6)
        self.assertNotIn("unknown_amount_entries", safe_revenue)
        self.assertNotIn("unknown_amount_distinct_customers", safe_revenue)
        self.assertNotIn("recorded_distinct_customers", safe_revenue)

        provider = {
            "charge_entries": 12, "distinct_customers": 10,
            "priced_entries": 2, "priced_distinct_customers": 1,
            "estimated_provider_usd": None,
        }
        safe_provider = suppress_small_cohorts("provider_estimates", [provider])[0]
        self.assertNotIn("priced_entries", safe_provider)
        self.assertNotIn("priced_distinct_customers", safe_provider)

    def test_subgroup_counts_fail_closed_when_supporting_customer_count_is_missing(self):
        from analytics.remote_mcp import suppress_small_cohorts

        row = {
            "ledger_entries": 12, "distinct_customers": 10,
            "recorded_amount_entries": 6, "recorded_rub": None,
            "estimated_amount_entries": 0, "estimated_rub": None,
            "unknown_amount_entries": 5,
        }
        result = suppress_small_cohorts("revenue", [row])[0]
        self.assertNotIn("unknown_amount_entries", result)
        self.assertNotIn("recorded_amount_entries", result)

    def test_tbank_receipts_require_five_distinct_customers(self):
        from analytics.remote_mcp import suppress_small_cohorts

        rows = [
            {"payment_count": 6, "distinct_customers": 1, "gross_receipts_rub": 750},
            {"payment_count": 6, "distinct_customers": 5, "gross_receipts_rub": 750},
        ]
        self.assertEqual(suppress_small_cohorts("tbank_receipts", rows), [rows[1]])

    def test_all_metric_suppression_fields_match_sql_views(self):
        from analytics.remote_mcp import COHORT_COUNT_FIELDS
        expected = {
            "payments":"ledger_entries",
            "free_usage":"completed_free_events",
            "payment_reconciliation":"unique_payment_keys",
            "token_refunds":"refund_entries",
            "provider_estimates":"charge_entries",
            "paid_generations":"charge_events",
            "provider_evidence":"task_count",
            "provider_usage":"task_count",
            "cash_refunds":"succeeded_refund_count",
            "revenue":"ledger_entries",
            "tbank_receipts":"payment_count",
        }
        self.assertEqual(COHORT_COUNT_FIELDS, expected)

    def test_missing_or_small_distinct_customer_count_is_suppressed(self):
        from analytics.remote_mcp import suppress_small_cohorts
        self.assertEqual(suppress_small_cohorts("paid_generations", [
            {"charge_events": 100, "tokens_charged": 500},
            {"charge_events": 100, "distinct_customers": 4, "tokens_charged": 500},
            {"charge_events": 100, "distinct_customers": True, "tokens_charged": 500},
            {"charge_events": 100, "distinct_customers": 5, "tokens_charged": 500},
        ]), [
            {"charge_events": 100, "distinct_customers": 5, "tokens_charged": 500},
        ])

    def test_missing_or_non_integer_cohort_count_is_suppressed(self):
        reader = Mock(return_value=[
            {"model":"unknown-count"},
            {"model":"invalid-count","charge_events":"9"},
            {"model":"boolean-count","charge_events":True},
        ])
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader, budget_consumer=Mock(return_value=True))
        headers = {"Accept":"application/json, text/event-stream",
                   "Authorization":"Bearer "+self.token(),
                   "MCP-Protocol-Version":"2025-03-26"}
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            client.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"initialize",
                "params":{"protocolVersion":"2025-03-26","capabilities":{},
                          "clientInfo":{"name":"test","version":"1"}}}, headers=headers)
            response = client.post("/mcp", json={"jsonrpc":"2.0","id":2,"method":"tools/call",
                "params":{"name":"get_metrics","arguments":{"metric":"paid_generations",
                    "start":"2026-01-01","end":"2026-01-02"}}}, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["result"]["structuredContent"], {"result":[]})

    def test_wrong_scope_is_rejected_before_reader_access(self):
        reader = Mock(return_value=[{"unique_clients": 3}])
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader, budget_consumer=Mock(return_value=True))
        headers = {
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + self.token(scope="profile"),
            "MCP-Protocol-Version": "2025-03-26",
        }
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            response = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers=headers,
            )
            self.assertEqual(response.status_code, 401)
        reader.assert_not_called()

    def test_public_liveness_is_independent_of_reader_and_verifier(self):
        reader = Mock(side_effect=RuntimeError("database unavailable"))
        self.verifier.keys.get_signing_key_from_jwt.side_effect = RuntimeError("JWKS unavailable")
        server = build_server(ISSUER, RESOURCE, self.verifier, reader=reader, budget_consumer=Mock(return_value=True))
        with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
            response = client.get("/healthz")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok"})
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.post("/healthz").status_code, 405)
            self.assertEqual(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream"}).status_code, 401)
        reader.assert_not_called()
        self.verifier.keys.get_signing_key_from_jwt.assert_not_called()

    def test_protected_resource_metadata_discovery_preserves_exact_issuer(self):
        for issuer in (ISSUER, ISSUER.rstrip("/")):
            with self.subTest(issuer=issuer):
                server = build_server(issuer, RESOURCE, self.verifier, reader=Mock())
                with TestClient(server.streamable_http_app(), base_url="https://analytics.example.test") as client:
                    response = client.get("/.well-known/oauth-protected-resource/mcp")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {
                        "resource": RESOURCE,
                        "authorization_servers": [issuer],
                        "bearer_methods_supported": ["header"],
                        "scopes_supported": ["analytics:read"],
                    })
                    self.assertEqual(response.headers["cache-control"], "public, max-age=300")
