import unittest
from unittest.mock import MagicMock

from app.services.partner_statement import checks, read_page, render, reconcile


class PartnerStatementTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(source_payment_id="<script>", referred_user_id=7,
                        payment_amount_rub="15.05", commission_percent=10,
                        commission_amount_rub="1.51")

    def test_rounding(self):
        self.assertEqual(checks(self.row, 8), "Совпадает с 10%")

    def test_flags(self):
        self.row.update(commission_amount_rub=2, commission_percent=15)
        result = checks(self.row, 7)
        for word in ("Совпадают", "Сумма", "Ставка"):
            self.assertIn(word, result)

    def test_missing(self):
        self.assertIn("Неполные", checks({}, 8))

    def test_escape_and_paging(self):
        html = render(8, [self.row], 51, 1)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("?page=2", html)
        self.assertNotIn("?page=3", render(8, [self.row], 51, 2))

    def test_partner_scope(self):
        db = MagicMock()
        query = db.table.return_value.select.return_value
        result = query.eq.return_value.order.return_value.order.return_value
        result.range.return_value.execute.return_value = MagicMock(data=[self.row], count=51)
        self.assertEqual(read_page(db, 8, 2), ([self.row], 51))
        query.eq.assert_called_once_with("partner_user_id", 8)
        result.range.assert_called_once_with(50, 99)
        result.range.return_value.execute.return_value = MagicMock(data=[], count=51)
        with self.assertRaises(ValueError):
            read_page(db, 8, 2)

    def audit(self, provider="tbank", count=1, **overrides):
        db = MagicMock()
        key = "12345678-1234-1234-1234-123456789012"
        source = ("tb-" if provider == "tbank" else "") + key
        self.row.update(source_payment_id=source, payment_provider=provider)
        hits = db.table.return_value.select.return_value.eq.return_value.in_.return_value
        hits.execute.return_value = MagicMock(data=[dict(source_payment_id=source)] * count, count=count)
        order = dict(id=key, payment_id=key, user_id=7, state="applied",
                     amount_kopecks=1505, amount_rub="15.05")
        order.update(overrides)
        query = db.table.return_value.select.return_value.in_.return_value
        query.execute.return_value = MagicMock(data=[order], count=1)
        reconcile(db, 8, [self.row])
        db.table.return_value.select.return_value.eq.assert_called_once_with("partner_user_id", 8)
        return self.row["_audit"]

    def test_tbank(self):
        self.assertIn("совпали", self.audit())

    def test_yookassa(self):
        self.assertIn("совпали", self.audit("yookassa"))

    def test_repeat_outside_page(self):
        self.assertIn("Повтор ID: 2", self.audit(count=2))

    def test_owner(self):
        self.assertIn("плательщика", self.audit(user_id=99))

    def test_amount(self):
        self.assertIn("сумму", self.audit(amount_kopecks=1506))

    def test_refund_state(self):
        self.assertIn("Нет статуса", self.audit(state="refunded"))

    def test_unavailable(self):
        self.assertIn("недоступна", self.audit(count=0))

    def test_untrusted_id(self):
        db = MagicMock()
        self.row.update(payment_provider="tbank")
        reconcile(db, 8, [self.row])
        db.table.assert_not_called()
        self.assertIn("формат", self.row["_audit"])
