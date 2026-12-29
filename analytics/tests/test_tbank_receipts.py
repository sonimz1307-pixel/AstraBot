import unittest

from analytics.tbank_receipts import _verified_tbank_orders


class TBankReceiptSelectionTests(unittest.TestCase):
    def test_empty_order_selection_is_rejected_before_database_query(self):
        class Cursor:
            executed = False

            def execute(self, *_args):
                self.executed = True

        cursor = Cursor()
        with self.assertRaisesRegex(ValueError, "nonempty list or tuple"):
            _verified_tbank_orders(cursor, [])
        self.assertFalse(cursor.executed)


if __name__ == "__main__":
    unittest.main()
