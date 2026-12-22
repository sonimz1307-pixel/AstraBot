"""Regression test for the in-place 013 -> 014/016 staging upgrade.

Uses only the disposable PostgreSQL instance from GitHub Actions, never a
hosted staging database. The test database and temporary role changes are
discarded even on failure.
"""
import os
import unittest

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from analytics.render_staging_bootstrap import DATABASE, _upgrade_provider_usage
from analytics.staging_bootstrap import (
    AUDIT, OWNERS, READER, ROOT, SOURCE_FIXTURE, _migration_body,
)


@unittest.skipUnless(os.getenv("NABEX_TEST_DSN"), "Requires disposable CI database")
class RenderStagingUsageUpgradeTests(unittest.TestCase):
    def test_upgrade_013_to_014_and_016_is_atomic_and_repeatable(self):
        params = conninfo_to_dict(os.environ["NABEX_TEST_DSN"])
        self.assertIn(params.get("host"), ("127.0.0.1", "localhost", "::1"))
        self.assertEqual(params.get("dbname"), "nabex_test")
        with psycopg.connect(**params, autocommit=True) as control:
            # Never reuse, reset, or delete an existing database.
            control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
            try:
                with psycopg.connect(**{**params, "dbname": DATABASE}, autocommit=True) as conn:
                    with conn.transaction(force_rollback=True):
                        for role in ("anon", "authenticated", "service_role", *OWNERS, READER):
                            exists = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=%s)", (role,)).fetchone()[0]
                            if not exists:
                                conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(role)))
                        conn.execute(sql.SQL("ALTER ROLE {} LOGIN NOINHERIT").format(sql.Identifier(READER)))
                        conn.execute(SOURCE_FIXTURE)
                        for path in sorted((ROOT / "sql").glob("*.sql")):
                            if path.name != AUDIT and path.name[:3] <= "013":
                                conn.execute(_migration_body(path))
                        # Match the ownership and grants installed by the
                        # original 8 December synthetic staging bootstrap.
                        conn.execute("""
                            GRANT CREATE, USAGE ON SCHEMA nabex_analytics TO staging_view_owner,
                                staging_budget_owner, staging_evidence_owner, staging_import_owner;
                            GRANT SELECT ON public.bot_users, public.workspace_accounts, public.bot_balance_ledger,
                                public.free_usage_events, public.yookassa_payment_intents, public.yookassa_refunds,
                                nabex_analytics.provider_generation_evidence,
                                nabex_analytics.provider_generation_status_events TO staging_view_owner;
                            GRANT SELECT, INSERT, DELETE ON nabex_analytics.query_access_budget TO staging_budget_owner;
                            GRANT SELECT, INSERT ON nabex_analytics.provider_generation_evidence,
                                nabex_analytics.provider_generation_status_events TO staging_evidence_owner;
                            GRANT SELECT, INSERT ON nabex_analytics.financial_import_documents,
                                nabex_analytics.financial_import_entries TO staging_import_owner;
                            ALTER FUNCTION nabex_analytics.consume_query_budget(bytea,text,date,date) OWNER TO staging_budget_owner;
                            ALTER FUNCTION nabex_analytics.persist_provider_generation_evidence(
                                text,text,text,text,text,text,timestamptz,text,timestamptz,text
                            ) OWNER TO staging_evidence_owner;
                            ALTER FUNCTION nabex_analytics.persist_financial_import_entry(text,text,text,text,jsonb)
                                OWNER TO staging_import_owner;
                        """)
                        for (view,) in conn.execute(
                            "SELECT viewname FROM pg_views WHERE schemaname='nabex_analytics'"
                        ).fetchall():
                            conn.execute(sql.SQL("ALTER VIEW {} OWNER TO staging_view_owner").format(
                                sql.Identifier("nabex_analytics", view)
                            ))
                        conn.execute("""
                            REVOKE CREATE ON SCHEMA nabex_analytics FROM staging_view_owner,
                                staging_budget_owner, staging_evidence_owner, staging_import_owner
                        """)
                        self.assertEqual(_upgrade_provider_usage(conn), (True, True, False))
                        conn.execute("RESET ROLE")
                        self.assertEqual(_upgrade_provider_usage(conn), (False, False, False))
                        conn.execute("RESET ROLE")
                        self.assertEqual(conn.execute("""
                            SELECT to_regclass('nabex_analytics.daily_tbank_receipts') IS NULL,
                                   NOT has_table_privilege('nabex_analytics_mcp',
                                       'nabex_analytics.provider_generation_usage_evidence','SELECT'),
                                   has_table_privilege('nabex_analytics_mcp',
                                       'nabex_analytics.daily_provider_usage_cost_estimate','SELECT')
                        """).fetchone(), (True, True, True))
            finally:
                control.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(DATABASE)))


if __name__ == "__main__":
    unittest.main()
