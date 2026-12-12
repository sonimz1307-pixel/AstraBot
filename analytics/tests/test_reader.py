import unittest
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

from analytics.reader import read_metrics
from analytics.economics import read_financial_metrics


class ReadOnlyReaderTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.cursor.description = [SimpleNamespace(name="metric_value")]
        self.cursor.fetchall.return_value = [(7,)]
        self.connection = Mock()
        self.connection.transaction.return_value = _Context()
        self.connection.cursor.return_value.__enter__ = Mock(return_value=self.cursor)
        self.connection.cursor.return_value.__exit__ = Mock(return_value=False)

    def test_clients_uses_read_only_transaction_and_returns_aggregate(self):
        rows = read_metrics(self.connection, "clients")
        self.assertEqual(rows, [{"metric_value": 7}])
        calls = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(calls[0], "SET TRANSACTION READ ONLY")
        self.assertEqual(calls[1], "SET LOCAL statement_timeout = '5s'")
        self.assertTrue(calls[2].startswith("SELECT * FROM nabex_analytics.client_totals"))

    def test_date_range_query_is_parameterized(self):
        rows = read_metrics(
            self.connection, "payments", date(2026, 1, 1), date(2026, 1, 3)
        )
        self.assertEqual(rows, [{"metric_value": 7}])
        self.assertEqual(
            self.cursor.execute.call_args_list[2].args[1],
            (date(2026, 1, 1), date(2026, 1, 3)),
        )

    def test_provider_evidence_metric_uses_aggregate_allowlisted_view(self):
        rows = read_financial_metrics(
            self.connection, "provider_evidence", date(2026, 1, 1), date(2026, 1, 3)
        )
        self.assertEqual(rows, [{"metric_value": 7}])
        calls = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(calls[0], "SET TRANSACTION READ ONLY")
        self.assertEqual(calls[1], "SET LOCAL statement_timeout = '5s'")
        self.assertIn("SELECT * FROM nabex_analytics.daily_provider_evidence", calls[2])
        self.assertEqual(
            self.cursor.execute.call_args_list[2].args[1],
            (date(2026, 1, 1), date(2026, 1, 3)),
        )

    def test_provider_usage_metric_uses_aggregate_allowlisted_view(self):
        rows = read_financial_metrics(
            self.connection, "provider_usage", date(2026, 1, 1), date(2026, 1, 3)
        )
        self.assertEqual(rows, [{"metric_value": 7}])
        calls = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(calls[0], "SET TRANSACTION READ ONLY")
        self.assertEqual(calls[1], "SET LOCAL statement_timeout = '5s'")
        self.assertIn("SELECT * FROM nabex_analytics.daily_provider_usage_cost_estimate", calls[2])
        self.assertEqual(
            self.cursor.execute.call_args_list[2].args[1],
            (date(2026, 1, 1), date(2026, 1, 3)),
        )

    def test_unknown_metric_is_rejected_before_database_access(self):
        with self.assertRaises(ValueError):
            read_metrics(self.connection, "drop_tables")
        self.connection.transaction.assert_not_called()

    def test_clients_rejects_date_arguments(self):
        with self.assertRaises(ValueError):
            read_metrics(self.connection, "clients", date(2026, 1, 1), date(2026, 1, 2))
        self.connection.transaction.assert_not_called()

    def test_date_range_is_bounded(self):
        with self.assertRaises(ValueError):
            read_metrics(self.connection, "payments", date(2026, 1, 1), date(2027, 1, 3))
        self.connection.transaction.assert_not_called()


class _Context:
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


if __name__ == "__main__":
    unittest.main()
