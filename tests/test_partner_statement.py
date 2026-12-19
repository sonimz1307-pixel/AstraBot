import unittest
from unittest.mock import MagicMock

from app.services.partner_statement import checks, read_page, render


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
