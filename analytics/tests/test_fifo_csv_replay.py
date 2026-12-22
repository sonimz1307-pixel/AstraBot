import csv
from decimal import Decimal
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from analytics.fifo_csv_replay import replay_staging_csv


FIXTURE = Path(__file__).parent / "fixtures" / "fifo_csv_staging"


def _rewrite_csv(path, mutate):
    original = path.read_bytes()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headings = reader.fieldnames
        rows = list(reader)
    mutate(rows)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headings)
        writer.writeheader()
        writer.writerows(rows)
    return original


class FifoCsvReplayTests(unittest.TestCase):
    def assert_baseline(self, directory):
        result = replay_staging_csv(directory)
        self.assertEqual(result["closing_balances"], {"owner_1": 0, "owner_2": 3})
        self.assertEqual(result["ledger_rows"], 13)
        fifo = result["fifo"]
        self.assertEqual(fifo["unconsumed_paid_tokens"], 3)
        self.assertEqual(fifo["unconsumed_bonus_tokens"], 0)
        workspace = [row for row in fifo["models"] if row["model"] == "Workspace"]
        self.assertEqual([row["attributed_revenue_rub"] for row in workspace], [Decimal("11")])
        self.assertEqual(
            [(row["payment_id"], row["tokens"], row["attributed_revenue_rub"])
             for row in fifo["allocations"] if row["model"] == "Workspace"],
            [("payment_1", 3, Decimal("6")), ("payment_2", 1, Decimal("5"))],
        )

    def assert_corruption_rejected(self, filename, mutate, error):
        with TemporaryDirectory() as directory:
            stage = Path(directory)
            shutil.copytree(FIXTURE, stage, dirs_exist_ok=True)
            path = stage / filename
            original = _rewrite_csv(path, mutate)

            with self.assertRaisesRegex(ValueError, error):
                replay_staging_csv(stage)
            path.write_bytes(original)
            self.assert_baseline(stage)

    def test_replays_clean_export(self):
        self.assert_baseline(FIXTURE)

    def test_rejects_missing_refund(self):
        self.assert_corruption_rejected("refunds.csv", lambda rows: rows.pop(_cross_refund_index(rows)),
                                        "Ledger contains unclassified entries")

    def test_rejects_duplicate_refund(self):
        self.assert_corruption_rejected("refunds.csv", lambda rows: rows.append(rows[_cross_refund_index(rows)].copy()),
                                        "Event differs from ledger")

    def test_rejects_wrong_refund_amount(self):
        self.assert_corruption_rejected("refunds.csv", lambda rows: rows[_cross_refund_index(rows)].update(tokens="2"),
                                        "Event differs from ledger")

    def test_rejects_refund_reassigned_to_another_charge_for_the_same_owner(self):
        self.assert_corruption_rejected(
            "refunds.csv", lambda rows: rows[_cross_refund_index(rows)].update(original_charge="ref_5"),
            "Refund does not match the original charge in ledger evidence",
        )

    def test_rejects_missing_transfer(self):
        self.assert_corruption_rejected("transfers.csv", list.clear, "Ledger contains unclassified entries")

    def test_rejects_duplicate_transfer(self):
        self.assert_corruption_rejected("transfers.csv", lambda rows: rows.append(rows[0].copy()),
                                        "Event differs from ledger")

    def test_rejects_wrong_transfer_amount(self):
        self.assert_corruption_rejected("transfers.csv", lambda rows: rows[0].update(tokens="5"),
                                        "Event differs from ledger")

    def test_rejects_duplicate_ledger_entry(self):
        self.assert_corruption_rejected("ledger.csv", lambda rows: rows.append(rows[0].copy()),
                                        "Missing or duplicate entry in ledger.csv")

    def test_rejects_offsetting_control_errors(self):
        self.assert_corruption_rejected("control_totals.csv", lambda rows: rows[1].update(purchased="5", debited="12"),
                                        "Ledger movement totals differ from controls")

    def test_rejects_a_refund_reference_to_a_missing_ledger_entry(self):
        self.assert_corruption_rejected(
            "refunds.csv", lambda rows: rows[_cross_refund_index(rows)].update(refund_entry="missing_entry"),
            "Missing ledger entry: missing_entry",
        )

    def test_rejects_ambiguous_debit_order_even_if_both_csvs_agree(self):
        with TemporaryDirectory() as directory:
            stage = Path(directory)
            shutil.copytree(FIXTURE, stage, dirs_exist_ok=True)
            ledger = stage / "ledger.csv"
            generations = stage / "generations.csv"
            tied_at = "2026-01-05T03:00:00+03:00"
            original_ledger = _rewrite_csv(ledger, lambda rows: next(
                row for row in rows if row["entry"] == "entry_6").update(at=tied_at))
            original_generations = _rewrite_csv(generations, lambda rows: next(
                row for row in rows if row["debit_entry"] == "entry_6").update(charged_at=tied_at))
            with self.assertRaisesRegex(ValueError, "ambiguous same-owner event timestamps"):
                replay_staging_csv(stage)
            ledger.write_bytes(original_ledger)
            generations.write_bytes(original_generations)
            self.assert_baseline(stage)


def _cross_refund_index(rows):
    return next(i for i, row in enumerate(rows) if row["evidence_status"] == "confirmed_cross_balance")
