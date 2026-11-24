import unittest
from decimal import Decimal as D

from apps.payments import rules as r
from apps.payments.rules import State, decide, decide_on_order_closed

FRESH = State(r.INITIATED, r.NO_ISSUE, D('0.00'), r.REFUND_NONE, D('0.00'))
EXP = D('500.00')


def run(state=FRESH, gw='PAID', paid='500.00', order='PENDING', other=False, expected=EXP):
    return decide(state=state, expected=expected, gw_status=gw, gw_paid=D(paid),
                  order_status=order, other_applied=other)


class MoneyArrivedTests(unittest.TestCase):
    def test_exact_payment(self):
        d = run()
        self.assertEqual((d.status, d.issue, d.refund_status, d.refund_amount), ('PAID', '', 'NONE', D('0.00')))
        self.assertTrue(d.applied)

    def test_amount_comparison_is_exact_not_float(self):
        self.assertTrue(run(gw='PAID', paid='500').applied)
        self.assertEqual(run(paid='499.99', gw='PARTIALLY_PAID').issue, 'UNDERPAID')
        self.assertEqual(run(paid='500.01', gw='OVERPAID').issue, 'OVERPAID')

    def test_underpaid_waits_for_top_up_without_refund(self):
        d = run(gw='PARTIALLY_PAID', paid='400.00')
        self.assertEqual((d.status, d.issue, d.refund_status, d.amount_received),
                         ('INITIATED', 'UNDERPAID', 'NONE', D('400.00')))
        self.assertFalse(d.applied)

    def test_underpaid_then_topped_up_becomes_paid_and_clears_issue(self):
        first = run(gw='PARTIALLY_PAID', paid='400.00')
        state = State(first.status, first.issue, first.amount_received, first.refund_status, first.refund_amount)
        d = run(state=state, gw='PAID', paid='500.00')
        self.assertEqual((d.status, d.issue, d.refund_status), ('PAID', '', 'NONE'))
        self.assertTrue(d.applied)

    def test_underpaid_after_checkout_closed_means_refund(self):
        closed = State(r.EXPIRED, '', D('0.00'), r.REFUND_NONE, D('0.00'))
        d = run(state=closed, gw='PARTIALLY_PAID', paid='400.00')
        self.assertEqual((d.refund_status, d.refund_amount), ('DUE', D('400.00')))

    def test_overpaid_applies_and_refunds_only_the_excess(self):
        d = run(gw='OVERPAID', paid='650.00')
        self.assertEqual((d.status, d.issue, d.refund_status, d.refund_amount), ('PAID', 'OVERPAID', 'DUE', D('150.00')))
        self.assertTrue(d.applied)

    def test_late_payment_on_closed_order_is_fully_refundable(self):
        for status in ('CANCELLED', 'REJECTED'):
            d = run(order=status)
            self.assertEqual((d.issue, d.refund_status, d.refund_amount), ('LATE_PAYMENT', 'DUE', D('500.00')))
            self.assertFalse(d.applied)

    def test_duplicate_payment_is_fully_refundable(self):
        d = run(other=True)
        self.assertEqual((d.issue, d.refund_status, d.refund_amount), ('DUPLICATE_PAYMENT', 'DUE', D('500.00')))
        self.assertFalse(d.applied)

    def test_closed_order_beats_duplicate_and_overpay(self):
        d = run(order='CANCELLED', other=True, gw='OVERPAID', paid='900.00')
        self.assertEqual((d.issue, d.refund_amount), ('LATE_PAYMENT', D('900.00')))

    def test_money_on_an_approved_order_is_applied(self):
        self.assertTrue(run(order='APPROVED').applied)

    def test_expired_checkout_paid_late_but_order_still_open_is_applied(self):
        closed = State(r.EXPIRED, '', D('0.00'), r.REFUND_NONE, D('0.00'))
        self.assertTrue(run(state=closed, order='PENDING').applied)


class IdempotencyTests(unittest.TestCase):
    """Applying the same gateway answer again and again must give the same result."""

    def settle(self, **kw):
        d = run(**kw)
        return State(d.status, d.issue, d.amount_received, d.refund_status, d.refund_amount), d

    def test_repeat_exact(self):
        s, d1 = self.settle()
        for _ in range(5):
            d = run(state=s)
            self.assertEqual((d.status, d.issue, d.refund_status, d.refund_amount, d.amount_received),
                             (d1.status, d1.issue, d1.refund_status, d1.refund_amount, d1.amount_received))

    def test_repeat_overpaid_does_not_grow_the_refund(self):
        s, _ = self.settle(gw='OVERPAID', paid='650.00')
        for _ in range(5):
            d = run(state=s, gw='OVERPAID', paid='650.00')
            self.assertEqual(d.refund_amount, D('150.00'))

    def test_repeat_late_payment(self):
        s, _ = self.settle(order='CANCELLED')
        d = run(state=s, order='CANCELLED')
        self.assertEqual((d.issue, d.refund_amount), ('LATE_PAYMENT', D('500.00')))

    def test_winner_stays_applied_when_rechecked_with_duplicate_present(self):
        s, _ = self.settle()
        # other_applied is computed EXCLUDING this payment, so a re-check of the winner sees False
        self.assertTrue(run(state=s, other=False).applied)


class NeverDowngradeTests(unittest.TestCase):
    PAID_STATE = State(r.PAID, '', D('500.00'), r.REFUND_NONE, D('0.00'))

    def test_paid_is_not_downgraded_by_failure_messages(self):
        for gw in ('FAILED', 'CANCELLED', 'EXPIRED', 'ABANDONED', 'PENDING'):
            d = run(state=self.PAID_STATE, gw=gw, paid='0.00')
            self.assertEqual(d.status, 'PAID', gw)
            self.assertEqual(d.amount_received, D('500.00'), gw)

    def test_paid_is_not_downgraded_by_a_lower_amount_report(self):
        d = run(state=self.PAID_STATE, gw='PARTIALLY_PAID', paid='100.00')
        self.assertEqual((d.status, d.amount_received), ('PAID', D('500.00')))

    def test_completed_refund_freezes_everything(self):
        frozen = State(r.PAID, 'LATE_PAYMENT', D('500.00'), r.REFUND_DONE, D('500.00'))
        for gw, paid in (('PAID', '500.00'), ('OVERPAID', '900.00'), ('FAILED', '0.00'), ('REVERSED', '0.00')):
            d = run(state=frozen, gw=gw, paid=paid, order='PENDING')
            self.assertEqual((d.status, d.issue, d.refund_status, d.refund_amount),
                             ('PAID', 'LATE_PAYMENT', 'DONE', D('500.00')), gw)
        d = decide_on_order_closed(frozen)
        self.assertEqual(d.refund_status, 'DONE')


class NonPaymentTests(unittest.TestCase):
    def test_pending_changes_nothing(self):
        d = run(gw='PENDING', paid='0.00')
        self.assertEqual((d.status, d.issue, d.refund_status), ('INITIATED', '', 'NONE'))

    def test_failed_and_expired(self):
        self.assertEqual(run(gw='FAILED', paid='0.00').status, 'FAILED')
        self.assertEqual(run(gw='CANCELLED', paid='0.00').status, 'FAILED')
        self.assertEqual(run(gw='EXPIRED', paid='0.00').status, 'EXPIRED')
        self.assertEqual(run(gw='ABANDONED', paid='0.00').status, 'EXPIRED')

    def test_money_status_with_zero_amount_is_treated_as_pending(self):
        d = run(gw='PAID', paid='0.00')
        self.assertEqual((d.status, d.refund_status), ('INITIATED', 'NONE'))

    def test_unknown_status_changes_nothing(self):
        d = run(gw='SOMETHING_NEW', paid='0.00')
        self.assertEqual(d.status, 'INITIATED')

    def test_partial_then_expired_makes_the_partial_money_refundable(self):
        partial = State(r.INITIATED, 'UNDERPAID', D('400.00'), r.REFUND_NONE, D('0.00'))
        d = run(state=partial, gw='EXPIRED', paid='400.00')
        self.assertEqual((d.status, d.refund_status, d.refund_amount), ('EXPIRED', 'DUE', D('400.00')))

    def test_reversal_after_paid_is_flagged_for_review(self):
        paid = State(r.PAID, '', D('500.00'), r.REFUND_NONE, D('0.00'))
        d = run(state=paid, gw='REVERSED', paid='0.00')
        self.assertEqual((d.status, d.issue, d.refund_status), ('PAID', 'REVERSED', 'NONE'))
        self.assertFalse(d.applied)

    def test_reversal_before_paid_just_fails(self):
        self.assertEqual(run(gw='REVERSED', paid='0.00').status, 'FAILED')


class OrderClosedTests(unittest.TestCase):
    def test_paid_then_order_closed_means_full_refund(self):
        paid = State(r.PAID, '', D('500.00'), r.REFUND_NONE, D('0.00'))
        d = decide_on_order_closed(paid)
        self.assertEqual((d.status, d.refund_status, d.refund_amount), ('PAID', 'DUE', D('500.00')))

    def test_overpaid_then_closed_refunds_everything_not_just_the_excess(self):
        s = State(r.PAID, 'OVERPAID', D('650.00'), r.REFUND_DUE, D('150.00'))
        d = decide_on_order_closed(s)
        self.assertEqual((d.refund_status, d.refund_amount), ('DUE', D('650.00')))

    def test_late_and_duplicate_keep_their_full_refund(self):
        for issue in ('LATE_PAYMENT', 'DUPLICATE_PAYMENT'):
            s = State(r.PAID, issue, D('500.00'), r.REFUND_DUE, D('500.00'))
            d = decide_on_order_closed(s)
            self.assertEqual((d.issue, d.refund_amount), (issue, D('500.00')))

    def test_unpaid_checkout_just_closes(self):
        d = decide_on_order_closed(FRESH)
        self.assertEqual((d.status, d.refund_status), ('EXPIRED', 'NONE'))

    def test_partial_money_on_closing_is_refundable(self):
        s = State(r.INITIATED, 'UNDERPAID', D('400.00'), r.REFUND_NONE, D('0.00'))
        d = decide_on_order_closed(s)
        self.assertEqual((d.status, d.refund_status, d.refund_amount), ('EXPIRED', 'DUE', D('400.00')))

    def test_closing_twice_changes_nothing(self):
        paid = State(r.PAID, '', D('500.00'), r.REFUND_NONE, D('0.00'))
        d1 = decide_on_order_closed(paid)
        s = State(d1.status, d1.issue, d1.amount_received, d1.refund_status, d1.refund_amount)
        d2 = decide_on_order_closed(s)
        self.assertEqual((d1.status, d1.refund_status, d1.refund_amount),
                         (d2.status, d2.refund_status, d2.refund_amount))

    def test_reversed_payment_has_nothing_to_refund(self):
        s = State(r.PAID, 'REVERSED', D('500.00'), r.REFUND_NONE, D('0.00'))
        self.assertEqual(decide_on_order_closed(s).refund_status, 'NONE')


if __name__ == '__main__':
    unittest.main()
