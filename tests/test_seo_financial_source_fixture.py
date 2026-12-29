"""Exercise the actual pinned PR #1 reconciliation modules."""
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from analytics.provider_cost_import import parse_provider_cost_csv
from analytics.payment_fee_import import parse_payment_fee_csv
from seo_financial_source_fixture import generation_expenses, payment_fee_expenses
from seo_conversion_offline import Visit, Payment, Refund, calculate

AT = datetime(2026, 1, 2, tzinfo=timezone.utc)
ACCOUNT = "fixture-account"
PROVIDER = "tbank:" + ACCOUNT

def cost_inputs():
    costs = parse_provider_cost_csv(
        "entry_id,provider,model,generation_ref,amount,currency,incurred_at,source_document,rate_to_rub,rate_date,rate_source\n"
        "fixture-cost,kie,video,fixture-job,10.25,RUB,2026-01-02T00:00:00+00:00,fixture-invoice,1,2026-01-02,fixture-rate\n")
    jobs = [{"generation_ref":"fixture-job","provider":"kie","model":"video",
             "status":"success","charge_ref":"fixture-charge","charge_reason":"generation"}]
    charges = [{"ref_id":"fixture-charge","reason":"generation","delta_tokens":-5}]
    return costs, jobs, charges, {"fixture-job":"fixture-customer"}

def fee_inputs():
    fees = parse_payment_fee_csv(
        "fee_id,payment_id,shop_account,amount,currency,charged_at,source_document,rate_to_rub,rate_date,rate_source\n"
        "fixture-fee,fixture-payment,fixture-account,3.10,RUB,2026-01-02T00:00:00+00:00,fixture-statement,1,2026-01-02,fixture-rate\n")
    payments = [{"payment_id":"fixture-payment","shop_account":ACCOUNT,"currency":"RUB"}]
    return fees, payments, {"fixture-payment":"fixture-order"}

class FinancialBridgeTests(unittest.TestCase):
    def costs(self, inputs=None):
        return generation_expenses(*(inputs if inputs is not None else cost_inputs()), account=ACCOUNT)

    def fees(self, inputs=None):
        return payment_fee_expenses(*(inputs if inputs is not None else fee_inputs()), account=ACCOUNT, provider=PROVIDER)

    def test_exact_cost_and_fee_attribution(self):
        expenses = self.costs() + self.fees()
        result = calculate([Visit("fixture-customer","video",AT)], [],
            [Payment(PROVIDER,"fixture-order","fixture-customer",AT,10000,"applied")],
            observed_from=AT-timedelta(days=1),as_of=AT+timedelta(days=1),
            refunds=[Refund(PROVIDER,"fixture-refund","fixture-order",AT,1000,"confirmed")],
            expenses=expenses)
        row = result["sources"]["video"]
        self.assertEqual(row["observed_generation_kopecks"],1025)
        self.assertEqual(row["observed_payment_fee_kopecks"],310)
        self.assertEqual(row["provisional_cash_contribution_kopecks"],7665)
        self.assertFalse(result["profit_available"])

    def test_missing_cost_charge(self):
        costs,jobs,charges,owners=cost_inputs()
        self.assertIsNone(self.costs((costs,jobs,[],owners)))

    def test_unknown_owner_not_inferred(self):
        costs,jobs,charges,owners=cost_inputs()
        self.assertIsNone(self.costs((costs,jobs,charges,{}))[0].customer)

    def test_ambiguous_invoice_lines(self):
        costs,jobs,charges,owners=cost_inputs()
        costs.append({**costs[0],"entry_id":"fixture-cost-two"})
        self.assertIsNone(self.costs((costs,jobs,charges,owners)))

    def test_missing_fee_not_zero(self):
        fees,payments,orders=fee_inputs()
        self.assertIsNone(self.fees(([],payments,orders)))

    def test_missing_fx_not_zero(self):
        fees,payments,orders=fee_inputs()
        fees[0]["amount_rub"]=None
        self.assertIsNone(self.fees((fees,payments,orders)))

    def test_explicit_zero_fee(self):
        fees,payments,orders=fee_inputs()
        fees[0]["amount"]=Decimal("0")
        fees[0]["amount_rub"]=Decimal("0")
        self.assertEqual(self.fees((fees,payments,orders)),[])

    def test_unknown_order_and_mixed_account(self):
        fees,payments,orders=fee_inputs()
        self.assertIsNone(self.fees((fees,payments,{})))
        fees[0]["shop_account"]="fixture-other"
        with self.assertRaises(ValueError):
            self.fees((fees,payments,orders))

    def test_unavailable_cost_source(self):
        self.assertIsNone(self.costs((None,[],[],{})))

    def test_reject_live_identifier_and_unverified_conversion(self):
        costs,jobs,charges,owners=cost_inputs()
        costs[0]["amount_rub"]=Decimal("10.26")
        self.assertIsNone(self.costs((costs,jobs,charges,owners)))
        costs[0]["entry_id"]="12345"
        with self.assertRaises(ValueError):
            self.costs((costs,jobs,charges,owners))


class TbankBridgeTests(unittest.TestCase):
    def row(self):
        return ("fixture-order", "fixture-customer", AT,
                ("fixture-order", "applied", AT, "fixture-customer", 5, None,
                 10025, "fixture-payment", "fixture-customer", 5, "tbank_topup",
                 "tbank", "fixture-order", "fixture-payment", "100.25",
                 "fixture-ledger", AT))

    def bridge(self, rows):
        from seo_financial_source_fixture import tbank_payments
        return tbank_payments(rows, account=ACCOUNT)

    def test_receipt_attribution(self):
        payments = self.bridge([self.row()])
        self.assertEqual(payments, [Payment(PROVIDER,"fixture-order","fixture-customer",AT,10025,"applied")])
        result = calculate([Visit("fixture-customer","video",AT)], [], payments,
            observed_from=AT-timedelta(days=1), as_of=AT+timedelta(days=1))
        self.assertEqual(result["sources"]["video"]["gross_confirmed_kopecks"],10025)

    def test_duplicate(self):
        self.assertIsNone(self.bridge([self.row(),self.row()]))

    def test_mismatched_amount(self):
        order, customer, at, evidence = self.row()
        e = list(evidence)
        e[14] = "100.24"
        self.assertIsNone(self.bridge([(order,customer,at,e)]))

    def test_unknown_owner(self):
        order, _, at, evidence = self.row()
        payments = self.bridge([(order,None,at,evidence)])
        result = calculate([], [], payments, observed_from=AT-timedelta(days=1),
                           as_of=AT+timedelta(days=1))
        self.assertEqual(result["unattributed_payments"]["gross_confirmed_kopecks"],10025)

    def test_unavailable_vs_empty(self):
        self.assertIsNone(self.bridge(None))
        self.assertEqual(self.bridge([]),[])

    def test_pending_order(self):
        order, customer, at, evidence = self.row()
        e = list(evidence)
        e[1] = "pending"
        self.assertIsNone(self.bridge([(order,customer,at,e)]))

    def test_wrong_owner(self):
        order, _, at, evidence = self.row()
        self.assertIsNone(self.bridge([(order,"fixture-other",at,evidence)]))

    def test_nonfixture_order(self):
        _, customer, at, evidence = self.row()
        with self.assertRaises(ValueError):
            self.bridge([("12345",customer,at,evidence)])


class TbankRefundBridgeTests(unittest.TestCase):
    def entry(self):
        return dict(entry_id="fixture-refund", order_id="fixture-order",
                    bank_payment_id="fixture-payment", source_ref="fixture-statement",
                    currency="RUB", amount_kopecks=2500, state="confirmed",
                    kind="cash_refund", effective_at=AT+timedelta(days=1))

    def bridge(self, entries, expected=("fixture-refund",)):
        from seo_financial_source_fixture import tbank_refunds
        return tbank_refunds([TbankBridgeTests().row()], entries, expected, account=ACCOUNT)

    def test_partial_and_full(self):
        for amount in (2500,10025):
            e = self.entry()
            e["amount_kopecks"] = amount
            refunds = self.bridge([e])
            result = calculate([Visit("fixture-customer","video",AT)], [],
                TbankBridgeTests().bridge([TbankBridgeTests().row()]),
                observed_from=AT-timedelta(days=1), as_of=AT+timedelta(days=2),
                refunds=refunds)
            self.assertEqual(result["totals"]["net_after_observed_refunds_kopecks"],10025-amount)

    def test_duplicate(self):
        self.assertIsNone(self.bridge([self.entry(),self.entry()]))

    def test_missing_evidence(self):
        self.assertIsNone(self.bridge([self.entry()],None))
        self.assertIsNone(self.bridge([]))
        self.assertEqual(self.bridge([],()),[])

    def test_invalid_refund(self):
        for key,value in (("amount_kopecks",10026),("bank_payment_id","fixture-other"),
                          ("kind","token_refund"),("state","pending"),
                          ("effective_at",None),("effective_at",AT-timedelta(days=1))):
            with self.subTest(key=key):
                self.assertIsNone(self.bridge([{**self.entry(),key:value}]))


class CombinedFinancialBridgeTests(unittest.TestCase):
    def test_combined_cash_contribution(self):
        from seo_conversion_offline import Expense
        payments = TbankBridgeTests().bridge([TbankBridgeTests().row()])
        refunds = TbankRefundBridgeTests().bridge([TbankRefundBridgeTests().entry()])
        expenses = FinancialBridgeTests().costs() + FinancialBridgeTests().fees()
        expenses.append(Expense("fixture-partner-ledger","fixture-reward","partner_reward",
                                AT,500,"confirmed",provider=PROVIDER,order="fixture-order"))
        result = calculate([Visit("fixture-customer","video",AT)], [], payments,
            observed_from=AT-timedelta(days=1), as_of=AT+timedelta(days=2),
            refunds=refunds, expenses=expenses)
        row = result["sources"]["video"]
        self.assertEqual(row["gross_confirmed_kopecks"],10025)
        self.assertEqual(row["observed_refund_kopecks"],2500)
        self.assertEqual(row["observed_expenses_kopecks"],1835)
        self.assertEqual(row["provisional_cash_contribution_kopecks"],5690)
        self.assertFalse(result["profit_available"])

    def test_duplicate_inputs_do_not_inflate_totals(self):
        payments = TbankBridgeTests().bridge([TbankBridgeTests().row()])
        refunds = TbankRefundBridgeTests().bridge([TbankRefundBridgeTests().entry()])
        expenses = FinancialBridgeTests().costs() + FinancialBridgeTests().fees()
        result = calculate([Visit("fixture-customer","video",AT)], [], payments*2,
            observed_from=AT-timedelta(days=1), as_of=AT+timedelta(days=2),
            refunds=refunds*2, expenses=expenses*2)
        self.assertEqual(result["totals"]["provisional_cash_contribution_kopecks"],6190)

    def test_missing_expenses_not_profit(self):
        payments = TbankBridgeTests().bridge([TbankBridgeTests().row()])
        refunds = TbankRefundBridgeTests().bridge([TbankRefundBridgeTests().entry()])
        result = calculate([Visit("fixture-customer","video",AT)], [], payments,
            observed_from=AT-timedelta(days=1), as_of=AT+timedelta(days=2),
            refunds=refunds, expenses=None)
        self.assertNotIn("provisional_cash_contribution_kopecks",result["totals"])
        self.assertFalse(result["profit_available"])
