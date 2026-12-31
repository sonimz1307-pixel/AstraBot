import unittest
import uuid

from kling3_telegram_handler import _new_kling3_billing_ref


class Kling3LegacyBillingReferenceTests(unittest.TestCase):
    def test_reference_is_a_uuid_accepted_by_billing_db(self):
        ref_id = _new_kling3_billing_ref()
        self.assertEqual(str(uuid.UUID(ref_id)), ref_id)


if __name__ == "__main__":
    unittest.main()
