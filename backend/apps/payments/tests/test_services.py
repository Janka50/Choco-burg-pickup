import json
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.orders.models import Order
from apps.payments import gateway as gw_module
from apps.payments import rules, services
from apps.payments.fake_gateway import FakeGateway
from apps.payments.gateway import GatewayError
from apps.payments.models import Payment, PaymentEvent
from apps.payments.services import PaymentError
from apps.users.models import User


@override_settings(ONLINE_PAYMENTS_ENABLED=True, PAYMENT_EXPIRY_MINUTES=30,
                   PAYMENT_REDIRECT_URL='https://app.example/payment/return')
class Base(TestCase):
    def setUp(self):
        self.gw = FakeGateway()
        gw_module.set_gateway(self.gw)
        self.addCleanup(gw_module.set_gateway, None)
        self.customer = User.objects.create_user('c@test.com', 'pw12345!')
        self.other = User.objects.create_user('o@test.com', 'pw12345!')
        self.order = self.make_order()

    def make_order(self, user=None, total='500.00', **kw):
        return Order.objects.create(user=user or self.customer, total_price=D(total),
                                    payment_method='ONLINE', **kw)

    def start(self, order=None):
        order = order or self.order
        return services.initiate_payment(order.pk, order.user)

    def at_gateway(self, payment, status='PAID', amount='500.00', method='CARD'):
        self.gw.set_status(payment.gateway_reference, status, D(amount), method)

    def webhook(self, payment, **kw):
        raw, sig = self.gw.webhook(payment.gateway_reference, **kw)
        return services.handle_webhook(raw, sig)

    def fresh(self, obj):
        obj.refresh_from_db()
        return obj

    def expire_checkout(self, payment):
        Payment.objects.filter(pk=payment.pk).update(expires_at=timezone.now() - timedelta(minutes=1))


class ConsistencyTests(TestCase):
    def test_rules_constants_match_the_model(self):
        self.assertEqual(Payment.Status.PAID, rules.PAID)
        self.assertEqual(Payment.Status.INITIATED, rules.INITIATED)
        self.assertEqual(Payment.Status.FAILED, rules.FAILED)
        self.assertEqual(Payment.Status.EXPIRED, rules.EXPIRED)
        for name in ('UNDERPAID', 'OVERPAID', 'LATE_PAYMENT', 'DUPLICATE_PAYMENT', 'REVERSED'):
            self.assertEqual(getattr(Payment.Issue, name), getattr(rules, name))
        self.assertEqual(Payment.RefundStatus.DUE, rules.REFUND_DUE)
        self.assertEqual(Payment.RefundStatus.DONE, rules.REFUND_DONE)
        self.assertEqual(Payment.RefundStatus.NONE, rules.REFUND_NONE)
        for status in rules.ORDER_CLOSED:
            self.assertIn(status, Order.Status.values)


class InitiateTests(Base):
    def test_checkout_uses_the_amount_from_our_database(self):
        p = self.start()
        self.assertEqual(self.gw.initialize_calls[0]['amount'], D('500.00'))
        self.assertEqual((p.status, p.amount_expected), ('INITIATED', D('500.00')))
        self.assertTrue(p.checkout_url and p.gateway_reference)
        self.assertTrue(p.reference.startswith(f"CB{self.order.pk}-"))
        self.assertIn(f"order={self.order.pk}", self.gw.initialize_calls[0]['redirect_url'])
        self.assertEqual(self.fresh(self.order).payment_method, 'ONLINE')
        self.assertGreater(p.expires_at, timezone.now() + timedelta(minutes=29))

    def test_pay_at_pickup_order_switches_to_online_when_paying(self):
        order = self.make_order()
        Order.objects.filter(pk=order.pk).update(payment_method='PAY_AT_PICKUP')
        self.start(order)
        self.assertEqual(self.fresh(order).payment_method, 'ONLINE')

    def test_double_click_reuses_the_open_checkout(self):
        a, b = self.start(), self.start()
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(len(self.gw.initialize_calls), 1)
        self.assertEqual(Payment.objects.count(), 1)

    def test_cannot_pay_someone_elses_order(self):
        with self.assertRaises(PaymentError):
            services.initiate_payment(self.order.pk, self.other)
        self.assertEqual(Payment.objects.count(), 0)

    @override_settings(ONLINE_PAYMENTS_ENABLED=False)
    def test_switch_off_blocks_everything(self):
        with self.assertRaises(PaymentError):
            self.start()
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(self.gw.initialize_calls, [])

    def test_only_pending_orders_can_be_paid(self):
        for status in ('APPROVED', 'REJECTED', 'COMPLETED', 'CANCELLED'):
            order = self.make_order(status=status)
            with self.assertRaises(PaymentError, msg=status):
                self.start(order)

    def test_an_already_paid_order_cannot_be_paid_again(self):
        p = self.start()
        self.at_gateway(p)
        services.verify_and_apply(p)
        with self.assertRaises(PaymentError):
            self.start()

    def test_gateway_down_keeps_a_failed_record_and_leaves_the_order_alone(self):
        self.gw.initialize_down = True
        with self.assertRaises(PaymentError):
            self.start()
        p = Payment.objects.get()
        self.assertEqual(p.status, 'FAILED')
        self.assertEqual(self.fresh(self.order).status, 'PENDING')
        self.assertTrue(PaymentEvent.objects.filter(payment=p).exists())

    def test_retry_after_a_failed_checkout_creates_a_fresh_one(self):
        self.gw.initialize_down = True
        with self.assertRaises(PaymentError):
            self.start()
        self.gw.initialize_down = False
        p = self.start()
        self.assertEqual(p.status, 'INITIATED')
        self.assertEqual(Payment.objects.count(), 2)


class WebhookTests(Base):
    def test_exact_payment_marks_the_order_paid(self):
        p = self.start()
        self.at_gateway(p)
        outcome = self.webhook(p)
        p = self.fresh(p)
        self.assertEqual(outcome.kind, 'processed')
        self.assertEqual((p.status, p.issue, p.refund_status, p.amount_received, p.method_used),
                         ('PAID', '', 'NONE', D('500.00'), 'CARD'))
        self.assertIsNotNone(p.paid_at)
        self.assertTrue(services.order_is_paid(self.order))

    def test_the_same_webhook_five_times_pays_once(self):
        p = self.start()
        self.at_gateway(p)
        for _ in range(5):
            self.assertEqual(self.webhook(p).kind, 'processed')
        p = self.fresh(p)
        self.assertEqual((p.status, p.amount_received, p.refund_status), ('PAID', D('500.00'), 'NONE'))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Payment.objects.filter(status='PAID').count(), 1)

    def test_bad_signature_is_rejected_and_logged(self):
        p = self.start()
        self.at_gateway(p)
        raw, _ = self.gw.webhook(p.gateway_reference)
        outcome = services.handle_webhook(raw, 'deadbeef')
        self.assertEqual(outcome.kind, 'rejected')
        self.assertEqual(self.fresh(p).status, 'INITIATED')
        self.assertTrue(PaymentEvent.objects.filter(signature_valid=False).exists())

    def test_missing_signature_is_rejected(self):
        p = self.start()
        self.at_gateway(p)
        raw, _ = self.gw.webhook(p.gateway_reference)
        self.assertEqual(services.handle_webhook(raw, None).kind, 'rejected')
        self.assertEqual(self.fresh(p).status, 'INITIATED')

    def test_tampered_body_with_a_real_signature_is_rejected(self):
        p = self.start()
        self.at_gateway(p)
        raw, sig = self.gw.webhook(p.gateway_reference)
        forged = raw.replace(b'PENDING', b'PAID').replace(b'"0.00"', b'"500.00"') + b' '
        self.assertEqual(services.handle_webhook(forged, sig).kind, 'rejected')

    def test_webhook_claiming_paid_while_the_gateway_says_pending_does_not_pay(self):
        p = self.start()  # gateway still reports PENDING / 0.00
        body = {'eventType': 'SUCCESSFUL_TRANSACTION', 'eventData': {
            'transactionReference': p.gateway_reference, 'paymentReference': p.reference,
            'amountPaid': '500.00', 'totalPayable': '500.00', 'paymentStatus': 'PAID'}}
        raw = json.dumps(body).encode()
        outcome = services.handle_webhook(raw, self.gw.sign(raw))  # correctly signed, but untrue
        p = self.fresh(p)
        self.assertEqual((outcome.kind, p.status), ('processed', 'INITIATED'))
        self.assertFalse(services.order_is_paid(self.order))

    def test_unknown_payment_is_ignored_but_logged(self):
        body = {'eventType': 'SUCCESSFUL_TRANSACTION', 'eventData': {
            'transactionReference': 'MNFY|nope', 'paymentReference': 'CB999-none'}}
        raw = json.dumps(body).encode()
        self.assertEqual(services.handle_webhook(raw, self.gw.sign(raw)).kind, 'ignored')
        self.assertTrue(PaymentEvent.objects.filter(note='no matching payment').exists())

    def test_unhandled_event_types_are_ignored(self):
        body = {'eventType': 'SUCCESSFUL_DISBURSEMENT', 'eventData': {'transactionReference': 'X'}}
        raw = json.dumps(body).encode()
        self.assertEqual(services.handle_webhook(raw, self.gw.sign(raw)).kind, 'ignored')

    def test_signed_garbage_is_ignored(self):
        raw = b'not json at all'
        self.assertEqual(services.handle_webhook(raw, self.gw.sign(raw)).kind, 'ignored')

    def test_gateway_outage_asks_for_a_retry_then_succeeds_later(self):
        p = self.start()
        self.at_gateway(p)
        self.gw.verify_down = True
        self.assertEqual(self.webhook(p).kind, 'retry')
        self.assertEqual(self.fresh(p).status, 'INITIATED')
        self.gw.verify_down = False
        self.assertEqual(self.webhook(p).kind, 'processed')
        self.assertEqual(self.fresh(p).status, 'PAID')

    @override_settings(MONNIFY_API_KEY='', MONNIFY_SECRET_KEY='', MONNIFY_CONTRACT_CODE='')
    def test_unconfigured_gateway_rejects_instead_of_crashing(self):
        gw_module.set_gateway(None)  # real gateway, no keys in test settings
        self.assertEqual(services.handle_webhook(b'{}', 'abc').kind, 'rejected')

    def test_every_webhook_leaves_an_audit_event(self):
        p = self.start()
        self.at_gateway(p)
        before = PaymentEvent.objects.count()
        self.webhook(p)
        services.handle_webhook(b'garbage', 'bad')
        self.assertGreaterEqual(PaymentEvent.objects.count(), before + 2)


class LostWebhookAndIntegrityTests(Base):
    def test_payment_is_found_without_any_webhook(self):
        p = self.start()
        self.at_gateway(p)
        payment, outcome = services.verify_and_apply(p)
        self.assertEqual((outcome, payment.status), ('applied', 'PAID'))
        self.assertTrue(services.order_is_paid(self.order))

    def test_unreachable_gateway_changes_nothing(self):
        p = self.start()
        self.at_gateway(p)
        self.gw.verify_down = True
        with self.assertRaises(GatewayError):
            services.verify_and_apply(p)
        self.assertEqual(self.fresh(p).status, 'INITIATED')

    def test_answer_for_a_different_payment_is_ignored(self):
        p = self.start()
        self.at_gateway(p)
        self.gw.transactions[p.gateway_reference]['payment_reference'] = 'CB-SOMEONE-ELSE'
        payment, outcome = services.verify_and_apply(p)
        self.assertEqual((outcome, payment.status), ('mismatch', 'INITIATED'))
        self.assertTrue(PaymentEvent.objects.filter(note__contains='reference mismatch').exists())


class AmountTests(Base):
    def test_underpaid_waits_then_topped_up_is_paid(self):
        p = self.start()
        self.at_gateway(p, 'PARTIALLY_PAID', '300.00')
        p, _ = services.verify_and_apply(p)
        self.assertEqual((p.status, p.issue, p.refund_status, p.amount_received),
                         ('INITIATED', 'UNDERPAID', 'NONE', D('300.00')))
        self.assertFalse(services.order_is_paid(self.order))
        self.at_gateway(p, 'PAID', '500.00')
        p, _ = services.verify_and_apply(p)
        self.assertEqual((p.status, p.issue), ('PAID', ''))
        self.assertTrue(services.order_is_paid(self.order))

    def test_overpaid_pays_the_order_and_flags_only_the_excess(self):
        p = self.start()
        self.at_gateway(p, 'OVERPAID', '650.00')
        p, _ = services.verify_and_apply(p)
        self.assertEqual((p.status, p.issue, p.refund_status, p.refund_amount),
                         ('PAID', 'OVERPAID', 'DUE', D('150.00')))
        self.assertTrue(services.order_is_paid(self.order))
        for _ in range(3):  # repeating must not grow the refund
            p, _ = services.verify_and_apply(p)
        self.assertEqual(p.refund_amount, D('150.00'))

    def test_whole_naira_amount_strings_compare_equal(self):
        p = self.start()
        self.at_gateway(p, 'PAID', '500')
        p, _ = services.verify_and_apply(p)
        self.assertEqual((p.status, p.issue), ('PAID', ''))


class LateDuplicateAndClosedTests(Base):
    def test_payment_after_the_order_was_cancelled_is_refundable_and_the_order_stays_cancelled(self):
        p = self.start()
        Order.objects.filter(pk=self.order.pk).update(status='CANCELLED')
        self.at_gateway(p)
        self.webhook(p)
        p = self.fresh(p)
        self.assertEqual((p.status, p.issue, p.refund_status, p.refund_amount),
                         ('PAID', 'LATE_PAYMENT', 'DUE', D('500.00')))
        self.assertEqual(self.fresh(self.order).status, 'CANCELLED')
        self.assertFalse(services.order_is_paid(self.order))

    def test_second_payment_for_a_paid_order_is_a_duplicate_refund(self):
        first = self.start()
        self.expire_checkout(first)             # lets a second checkout be created
        second = self.start()
        self.assertNotEqual(first.pk, second.pk)
        self.at_gateway(first)
        self.at_gateway(second)
        services.verify_and_apply(first)
        services.verify_and_apply(second)
        first, second = self.fresh(first), self.fresh(second)
        self.assertEqual((first.issue, first.refund_status), ('', 'NONE'))
        self.assertEqual((second.issue, second.refund_status, second.refund_amount),
                         ('DUPLICATE_PAYMENT', 'DUE', D('500.00')))
        services.verify_and_apply(first)         # re-checking the winner keeps it applied
        self.assertEqual(self.fresh(first).issue, '')
        self.assertTrue(services.order_is_paid(self.order))

    def test_reject_or_cancel_after_paying_makes_a_full_refund_due(self):
        for closed in ('REJECTED', 'CANCELLED'):
            order = self.make_order()
            p = self.start(order)
            self.at_gateway(p)
            services.verify_and_apply(p)
            Order.objects.filter(pk=order.pk).update(status=closed)
            services.close_order_payments(order.pk, f"Order {closed.lower()}")
            p = self.fresh(p)
            self.assertEqual((p.refund_status, p.refund_amount), ('DUE', D('500.00')), closed)
            self.assertIn(closed.lower(), p.refund_note)
            services.close_order_payments(order.pk)  # twice is harmless
            self.assertEqual(self.fresh(p).refund_amount, D('500.00'))

    def test_closing_an_unpaid_order_just_closes_the_checkout(self):
        p = self.start()
        Order.objects.filter(pk=self.order.pk).update(status='CANCELLED')
        services.close_order_payments(self.order.pk)
        p = self.fresh(p)
        self.assertEqual((p.status, p.refund_status), ('EXPIRED', 'NONE'))

    def test_paying_the_closed_checkout_afterwards_is_still_caught(self):
        p = self.start()
        Order.objects.filter(pk=self.order.pk).update(status='CANCELLED')
        services.close_order_payments(self.order.pk)
        self.at_gateway(p)
        services.verify_and_apply(p)
        p = self.fresh(p)
        self.assertEqual((p.issue, p.refund_status, p.refund_amount), ('LATE_PAYMENT', 'DUE', D('500.00')))

    def test_a_paid_payment_is_never_downgraded_by_later_failure_reports(self):
        p = self.start()
        self.at_gateway(p)
        services.verify_and_apply(p)
        for status in ('FAILED', 'EXPIRED', 'PENDING', 'CANCELLED'):
            self.at_gateway(p, status, '0.00')
            p, _ = services.verify_and_apply(p)
            self.assertEqual((p.status, p.amount_received), ('PAID', D('500.00')), status)

    def test_reversal_after_payment_unpays_the_order_and_flags_it(self):
        p = self.start()
        self.at_gateway(p)
        services.verify_and_apply(p)
        self.at_gateway(p, 'REVERSED', '0.00')
        p, _ = services.verify_and_apply(p)
        self.assertEqual((p.status, p.issue), ('PAID', 'REVERSED'))
        self.assertFalse(services.order_is_paid(self.order))


class RefundTests(Base):
    def late_payment(self):
        p = self.start()
        Order.objects.filter(pk=self.order.pk).update(status='CANCELLED')
        self.at_gateway(p)
        services.verify_and_apply(p)
        return self.fresh(p)

    def test_marking_a_refund_done_freezes_the_payment(self):
        p = self.late_payment()
        services.mark_refunded(p.pk, 'sent via Monnify dashboard')
        p = self.fresh(p)
        self.assertEqual((p.refund_status, p.refund_amount), ('DONE', D('500.00')))
        self.assertIsNotNone(p.refunded_at)
        for status, amount in (('PAID', '500.00'), ('OVERPAID', '900.00'), ('REVERSED', '0.00'), ('FAILED', '0.00')):
            self.at_gateway(p, status, amount)
            p, _ = services.verify_and_apply(p)
            self.assertEqual((p.status, p.issue, p.refund_status, p.refund_amount),
                             ('PAID', 'LATE_PAYMENT', 'DONE', D('500.00')), status)

    def test_cannot_refund_when_nothing_is_due(self):
        p = self.start()
        with self.assertRaises(PaymentError):
            services.mark_refunded(p.pk)

    def test_cannot_mark_the_same_refund_done_twice(self):
        p = self.late_payment()
        services.mark_refunded(p.pk)
        with self.assertRaises(PaymentError):
            services.mark_refunded(p.pk)


class ExpiryTests(Base):
    def test_unpaid_checkout_expires_and_cancels_the_online_order(self):
        p = self.start()
        self.expire_checkout(p)
        self.assertEqual(services.expire_due_payments(), 1)
        self.assertEqual(self.fresh(p).status, 'EXPIRED')
        self.assertEqual(self.fresh(self.order).status, 'CANCELLED')

    def test_a_lost_webhook_is_caught_before_expiring(self):
        p = self.start()
        self.at_gateway(p)                       # paid at the gateway, webhook never arrived
        self.expire_checkout(p)
        self.assertEqual(services.expire_due_payments(), 0)
        self.assertEqual(self.fresh(p).status, 'PAID')
        self.assertEqual(self.fresh(self.order).status, 'PENDING')

    def test_gateway_outage_at_expiry_never_cancels_blindly(self):
        p = self.start()
        self.expire_checkout(p)
        self.gw.verify_down = True
        self.assertEqual(services.expire_due_payments(), 0)
        self.assertEqual(self.fresh(p).status, 'INITIATED')
        self.assertEqual(self.fresh(self.order).status, 'PENDING')

    def test_checkouts_still_in_time_are_untouched(self):
        p = self.start()
        self.assertEqual(services.expire_due_payments(), 0)
        self.assertEqual(self.fresh(p).status, 'INITIATED')

    def test_an_order_with_another_live_checkout_is_not_cancelled(self):
        first = self.start()
        self.expire_checkout(first)
        second = self.start()
        services.expire_due_payments()
        self.assertEqual(self.fresh(first).status, 'EXPIRED')
        self.assertEqual(self.fresh(second).status, 'INITIATED')
        self.assertEqual(self.fresh(self.order).status, 'PENDING')

    def test_partial_money_then_expiry_makes_the_partial_money_refundable(self):
        p = self.start()
        self.at_gateway(p, 'PARTIALLY_PAID', '300.00')
        services.verify_and_apply(p)
        self.expire_checkout(p)
        self.gw.set_status(p.gateway_reference, 'PARTIALLY_PAID', D('300.00'))
        services.expire_due_payments()
        p = self.fresh(p)
        self.assertEqual((p.status, p.refund_status, p.refund_amount), ('EXPIRED', 'DUE', D('300.00')))
        self.assertEqual(self.fresh(self.order).status, 'CANCELLED')

    def test_running_expiry_twice_is_harmless(self):
        p = self.start()
        self.expire_checkout(p)
        services.expire_due_payments()
        self.assertEqual(services.expire_due_payments(), 0)
        self.assertEqual(self.fresh(self.order).status, 'CANCELLED')
