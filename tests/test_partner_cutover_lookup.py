import unittest
from types import SimpleNamespace
from app.services.partner_cutover_lookup import resolve_payment


class Store:
    def __init__(self, rows):
        self.rows = rows

    def table(self, name):
        return self

    def select(self, fields):
        return self

    def eq(self, key, value):
        self.matches = [r for r in self.rows if str(r.get(key)) == value]
        return self

    def limit(self, count):
        self.matches = self.matches[:count]
        return self

    def execute(self):
        return SimpleNamespace(data=self.matches)


class LookupTests(unittest.TestCase):
    cutoff = "2026-12-20T18:00:00Z"
    order = "00000000-0000-4000-8000-000000000001"

    def row(self, **kwargs):
        return dict(id=self.order, bank_payment_id="123", state="applied",
                    applied_at=self.cutoff, **kwargs)

    def test_tbank_aliases(self):
        for identity in ("123", self.order, "tb-" + self.order):
            self.assertEqual(resolve_payment(Store([self.row()]), "tbank", identity, self.cutoff),
                             {"route": "tokens", "payment_id": "123"})

    def test_ambiguous(self):
        other = dict(self.row(), id="00000000-0000-4000-8000-000000000002",
                     bank_payment_id=self.order)
        self.assertEqual(resolve_payment(Store([self.row(), other]), "tbank", self.order, self.cutoff),
                         {"route": "review"})

    def test_unapplied(self):
        row = dict(self.row(), state="pending")
        self.assertEqual(resolve_payment(Store([row]), "tbank", "123", self.cutoff), {"route": "review"})

    def test_yookassa(self):
        row = dict(payment_id="payment", state="applied", applied_at="2026-12-19T18:00:00Z")
        self.assertEqual(resolve_payment(Store([row]), "yookassa", "payment", self.cutoff),
                         {"route": "rub", "payment_id": "payment"})
