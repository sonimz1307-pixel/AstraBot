import sqlite3
import unittest
from pathlib import Path

SQL = (Path(__file__).resolve().parents[1] / "scripts/partner_token_preflight.sql").read_text()


class Preflight(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        self.db = db
        db.executescript("""
        CREATE TABLE partner_profiles(user_id);
        CREATE TABLE partner_balances(partner_user_id,earned_total_rub,available_balance_rub,paid_total_rub,pending_payout_balance_rub);
        CREATE TABLE partner_payouts(partner_user_id,status,amount_rub);
        CREATE TABLE partner_referrals(partner_user_id,referred_user_id);
        CREATE TABLE partner_commissions(partner_user_id,referred_user_id,payment_provider,source_payment_id,purchased_tokens,payment_amount_rub,commission_amount_rub);
        CREATE TABLE nabex_tbank_orders(id,user_id,tokens,amount_kopecks,state,plan_code);
        CREATE TABLE yookassa_payment_intents(payment_id,user_id,tokens,amount_rub,state,provider_status,payment_type,plan_code);
        INSERT INTO partner_profiles VALUES(1),(2);
        INSERT INTO partner_balances VALUES(1,30,30,0,0),(2,0,0,0,0);
        INSERT INTO partner_referrals VALUES(1,3);
        INSERT INTO partner_commissions VALUES(1,3,'tbank','tb-x',101,100,10),(1,3,'yookassa','y',200,200,20);
        INSERT INTO nabex_tbank_orders VALUES('x',3,101,10000,'applied',NULL);
        INSERT INTO yookassa_payment_intents VALUES('y',3,200,200,'applied','succeeded','topup',NULL);
        """)

    def rows(self):
        return self.db.execute(SQL).fetchall()

    def test_both_and_zero(self):
        self.db.execute("PRAGMA query_only=ON")
        a,b = self.rows()
        self.assertEqual((a["expected_rows"],a["gross_tenths"],b["gross_tenths"]), (2,301,0))
        self.assertEqual(a["next_check"], "check_refunds_and_bonuses")

    def test_duplicates(self):
        self.db.execute("INSERT INTO partner_commissions VALUES(2,3,'tbank','tb-x',101,100,10)")
        self.assertEqual([x["unmatched"] for x in self.rows()], [1,1])

    def test_sub_and_refund(self):
        self.db.execute("UPDATE nabex_tbank_orders SET plan_code='monthly'")
        self.db.execute("UPDATE yookassa_payment_intents SET provider_status='refunded'")
        self.assertEqual(self.rows()[0]["unmatched"],2)

    def test_yookassa_subscription_or_unknown(self):
        for kind, plan in [('subscription', None), ('topup', 'monthly'), (None, None)]:
            self.db.execute("UPDATE yookassa_payment_intents SET payment_type=?, plan_code=?", (kind, plan))
            row = self.rows()[0]
            self.assertEqual((row['unmatched'], row['gross_tenths'], row['next_check']), (1, 101, 'review'))

    def test_missing(self):
        self.db.execute("DELETE FROM partner_commissions")
        self.assertEqual(self.rows()[0]["orders_without_commission"],2)

    def test_paid(self):
        self.db.executescript("""
        INSERT INTO partner_payouts VALUES(1,'paid',10);
        UPDATE partner_balances SET available_balance_rub=20,paid_total_rub=10 WHERE partner_user_id=1;
        """)
        self.assertEqual(self.rows()[0]["next_check"], "check_allocations")
        self.db.execute("UPDATE partner_payouts SET status='processing'")
        self.assertEqual(self.rows()[0]["next_check"], "review")
