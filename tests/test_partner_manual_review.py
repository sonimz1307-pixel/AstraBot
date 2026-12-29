import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from app.services.partner_manual_review import record_review, reviewer_identity


class ManualReviewTests(unittest.TestCase):
    def test_requires_recent_allowed_verified_identity(self):
        verified = {"user": {"id": 42}, "data": {"auth_date": "1000"}}
        self.assertEqual(reviewer_identity(verified, {42}, 1300), 42)
        for allowed, now in (({7}, 1000), ({42}, 1301), ({42}, 999)):
            with self.subTest(allowed=allowed, now=now), self.assertRaises(ValueError):
                reviewer_identity(verified, allowed, now)
        with self.assertRaises(ValueError):
            reviewer_identity({"user": {"id": 42}}, {42}, 1000)

    def test_records_only_review_rpc(self):
        request, event = uuid4(), uuid4()
        client = Mock()
        client.rpc.return_value.execute.return_value = SimpleNamespace(data=str(request))
        result = record_review(client, request_id=request, event_id=event, reviewer_id=42,
                               decision="escalate", evidence_reference=" case-1 ")
        self.assertEqual(result, str(request))
        client.rpc.assert_called_once_with("nabex_record_partner_refund_review", {
            "p_request_id": str(request), "p_event_id": str(event), "p_reviewer_id": 42,
            "p_decision": "escalate", "p_evidence_reference": "case-1",
        })

    def test_invalid_decision_never_calls_rpc(self):
        client = Mock()
        with self.assertRaises(ValueError):
            record_review(client, request_id=uuid4(), event_id=uuid4(), reviewer_id=42,
                          decision="debit", evidence_reference="case-1")
        client.rpc.assert_not_called()

    def test_unconfirmed_receipt_is_failure(self):
        client = Mock()
        client.rpc.return_value.execute.return_value = SimpleNamespace(data=None)
        with self.assertRaises(RuntimeError):
            record_review(client, request_id=uuid4(), event_id=uuid4(), reviewer_id=42,
                          decision="reviewed_no_adjustment", evidence_reference="case-2")
