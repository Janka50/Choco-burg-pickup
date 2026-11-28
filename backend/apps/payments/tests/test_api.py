import json
from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.orders.models import Order, OrderItem
from apps.payments import gateway as gw_module
from apps.payments import services
from apps.payments.fake_gateway import FakeGateway
from apps.payments.models import Payment
from apps.products.models import Product
from apps.users.models import User

WEBHOOK = '/api/payments/webhook/monnify/'


@override_settings(ONLINE_PAYMENTS_ENABLED=True, PAYMENT_EXPIRY_MINUTES=30,
                   PAYMENT_REDIRECT_URL='https://app.example/payment/return')
class ApiBase(TestCase):
    def setUp(self):
        self.gw = FakeGateway()
        gw_module.set_gateway(self.gw)
        self.addCleanup(gw_module.set_gateway, None)
        self.customer = User.objects.create_user('c@test.com', 'pw12345!')
        self.other = User.objects.create_user('o@test.com', 'pw12345!')
        self.admin = User.objects.create_user('a@test.com', 'pw12345!', role='admin')
        self.order, self.product = self.make_order()

    # ── helpers ──────────────────────────────────────────────────────────
    def make_order(self, qty=2, stock=10, user=None, method='ONLINE'):
        product = Product.objects.create(name='Choco Bar', price=D('250.00'), stock_quantity=stock)
        order = Order.objects.create(user=user or self.customer, total_price=D('250.00') * qty,
                                     payment_method=method)
        OrderItem.objects.create(order=order, product=product, product_name='Choco Bar',
                                 quantity=qty, price_snapshot=D('250.00'))
        return order, product

    def api_client(self, user=None):
        c = APIClient()
        if user is not None:
            c.force_authenticate(user)
        return c

    def get(self, url, user=None):
        return self.api_client(user).get(url, secure=True)

    def post(self, url, data=None, user=None):
        return self.api_client(user).post(url, data or {}, format='json', secure=True)

    def patch(self, url, data=None, user=None):
        return self.api_client(user).patch(url, data or {}, format='json', secure=True)

    def initiate(self, order=None, user=None):
        order = order or self.order
        r = self.post(f'/api/payments/orders/{order.pk}/initiate/', user=user or order.user)
        self.assertEqual(r.status_code, 200, r.content)
        return Payment.objects.get(pk=r.json()['id'])

    def at_gateway(self, payment, status='PAID', amount=None, method='CARD'):
        amount = amount if amount is not None else str(payment.amount_expected)
        self.gw.set_status(payment.gateway_reference, status, D(str(amount)), method)

    def paid(self, order=None):
        """Create a checkout and complete it at the gateway, then let the server notice."""
        p = self.initiate(order)
        self.at_gateway(p)
        services.verify_and_apply(p)
        return Payment.objects.get(pk=p.pk)

    def fresh(self, obj):
        obj.refresh_from_db()
        return obj

    def expire_checkout(self, payment):
        Payment.objects.filter(pk=payment.pk).update(expires_at=timezone.now() - timedelta(minutes=1))

    def send_webhook(self, payment, signature='auto'):
        raw, sig = self.gw.webhook(payment.gateway_reference)
        sig = sig if signature == 'auto' else signature
        extra = {'HTTP_MONNIFY_SIGNATURE': sig} if sig is not None else {}
        return APIClient().post(WEBHOOK, data=raw, content_type='application/json', secure=True, **extra)


class ConfigAndInitiateApiTests(ApiBase):
    def test_config_requires_login_and_reports_the_switch(self):
        self.assertEqual(self.get('/api/payments/config/').status_code, 401)
        self.assertTrue(self.get('/api/payments/config/', self.customer).json()['online_payments_enabled'])
        with self.settings(ONLINE_PAYMENTS_ENABLED=False):
            self.assertFalse(self.get('/api/payments/config/', self.customer).json()['online_payments_enabled'])

    def test_initiate_requires_login(self):
        self.assertEqual(self.post(f'/api/payments/orders/{self.order.pk}/initiate/').status_code, 401)

    def test_customer_gets_a_checkout_and_no_internal_fields(self):
        r = self.post(f'/api/payments/orders/{self.order.pk}/initiate/', user=self.customer)
        data = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(data['status'], 'INITIATED')
        self.assertTrue(data['checkout_url'].startswith('https://fake.checkout'))
        self.assertEqual(data['amount_expected'], '500.00')
        for hidden in ('gateway_reference', 'issue', 'refund_note', 'order'):
            self.assertNotIn(hidden, data)

    def test_cannot_start_payment_for_someone_elses_order(self):
        r = self.post(f'/api/payments/orders/{self.order.pk}/initiate/', user=self.other)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)

    def test_switch_off_refuses(self):
        with self.settings(ONLINE_PAYMENTS_ENABLED=False):
            r = self.post(f'/api/payments/orders/{self.order.pk}/initiate/', user=self.customer)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)


class StatusApiTests(ApiBase):
    def status(self, order=None, user=None):
        order = order or self.order
        return self.get(f'/api/payments/orders/{order.pk}/status/', user or self.customer)

    def test_requires_login_and_hides_other_peoples_orders(self):
        self.assertEqual(self.get(f'/api/payments/orders/{self.order.pk}/status/').status_code, 401)
        self.assertEqual(self.status(user=self.other).status_code, 404)
        self.assertEqual(self.status(user=self.admin).status_code, 200)

    def test_waiting_then_paid_without_any_webhook(self):
        p = self.initiate()
        first = self.status().json()
        self.assertEqual((first['payment_status'], first['paid']), ('AWAITING_PAYMENT', False))
        self.at_gateway(p)
        Payment.objects.filter(pk=p.pk).update(last_verified_at=timezone.now() - timedelta(seconds=30))
        second = self.status().json()
        self.assertEqual((second['payment_status'], second['paid']), ('PAID', True))

    def test_polling_does_not_hammer_the_gateway(self):
        self.initiate()
        for _ in range(4):
            self.status()
        self.assertEqual(len(self.gw.verify_calls), 1)

    def test_gateway_outage_still_answers(self):
        self.initiate()
        self.gw.verify_down = True
        r = self.status()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['payment_status'], 'AWAITING_PAYMENT')

    def test_expired_checkout_is_settled_when_the_screen_asks(self):
        p = self.initiate()
        self.expire_checkout(p)
        data = self.status().json()
        self.assertEqual(data['order_status'], 'CANCELLED')
        self.assertEqual(data['payment_status'], 'NOT_REQUIRED')

    def test_order_with_no_payment_reports_unpaid(self):
        data = self.status().json()
        self.assertEqual((data['payment_status'], data['payment']), ('UNPAID', None))


class WebhookApiTests(ApiBase):
    def test_valid_webhook_pays_the_order(self):
        p = self.initiate()
        self.at_gateway(p)
        r = self.send_webhook(p)
        self.assertEqual((r.status_code, r.json()['status']), (200, 'processed'))
        self.assertEqual(self.fresh(p).status, 'PAID')
        self.assertTrue(services.order_is_paid(self.order))

    def test_bad_or_missing_signature_is_401_and_changes_nothing(self):
        p = self.initiate()
        self.at_gateway(p)
        self.assertEqual(self.send_webhook(p, signature='deadbeef').status_code, 401)
        self.assertEqual(self.send_webhook(p, signature=None).status_code, 401)
        self.assertEqual(self.fresh(p).status, 'INITIATED')

    def test_gateway_outage_returns_503_so_monnify_retries(self):
        p = self.initiate()
        self.at_gateway(p)
        self.gw.verify_down = True
        self.assertEqual(self.send_webhook(p).status_code, 503)
        self.gw.verify_down = False
        self.assertEqual(self.send_webhook(p).status_code, 200)
        self.assertEqual(self.fresh(p).status, 'PAID')

    def test_unknown_payment_is_200_so_monnify_stops_retrying(self):
        body = {'eventType': 'SUCCESSFUL_TRANSACTION', 'eventData': {'transactionReference': 'MNFY|zzz'}}
        raw = json.dumps(body).encode()
        r = APIClient().post(WEBHOOK, data=raw, content_type='application/json', secure=True,
                             HTTP_MONNIFY_SIGNATURE=self.gw.sign(raw))
        self.assertEqual(r.status_code, 200)

    def test_works_even_when_online_payments_are_switched_off(self):
        p = self.initiate()
        self.at_gateway(p)
        with self.settings(ONLINE_PAYMENTS_ENABLED=False):
            self.assertEqual(self.send_webhook(p).status_code, 200)
        self.assertEqual(self.fresh(p).status, 'PAID')

    def test_the_webhook_is_never_rate_limited(self):
        p = self.initiate()
        raw, _ = self.gw.webhook(p.gateway_reference)
        codes = {APIClient().post(WEBHOOK, data=raw, content_type='application/json', secure=True,
                                  HTTP_MONNIFY_SIGNATURE='bad').status_code for _ in range(120)}
        self.assertEqual(codes, {401})  # a 429 here would mean real payment notices could be dropped


class AdminApiTests(ApiBase):
    def late_payment(self):
        p = self.initiate()
        Order.objects.filter(pk=self.order.pk).update(status='CANCELLED')
        self.at_gateway(p)
        services.verify_and_apply(p)
        return self.fresh(p)

    def test_admin_only(self):
        for url in ('/api/payments/admin/', '/api/payments/admin/1/'):
            self.assertEqual(self.get(url).status_code, 401)
            self.assertEqual(self.get(url, self.customer).status_code, 403)

    def test_attention_list_and_totals(self):
        late = self.late_payment()
        order2, _ = self.make_order()
        self.initiate(order2)  # an ordinary waiting checkout: not "attention"
        r = self.get('/api/payments/admin/?attention=1', self.admin).json()
        self.assertEqual(r['count'], 1)
        self.assertEqual(r['results'][0]['id'], late.pk)
        self.assertEqual((r['results'][0]['issue'], r['results'][0]['refund_status']), ('LATE_PAYMENT', 'DUE'))
        self.assertEqual((r['summary']['refunds_due'], r['summary']['refunds_due_total']), (1, '500.00'))
        everything = self.get('/api/payments/admin/', self.admin).json()
        self.assertEqual(everything['count'], 2)

    def test_search_by_order_reference_and_customer(self):
        self.initiate()
        ref = f"ORD-{self.order.pk:06d}"
        self.assertEqual(self.get(f'/api/payments/admin/?q={ref}', self.admin).json()['count'], 1)
        self.assertEqual(self.get('/api/payments/admin/?q=c@test', self.admin).json()['count'], 1)
        self.assertEqual(self.get('/api/payments/admin/?q=nobody', self.admin).json()['count'], 0)

    def test_detail_shows_the_audit_trail(self):
        p = self.initiate()
        d = self.get(f'/api/payments/admin/{p.pk}/', self.admin).json()
        self.assertEqual(d['order_reference'], f"ORD-{self.order.pk:06d}")
        self.assertEqual(d['customer'], 'c@test.com')
        self.assertTrue(len(d['events']) >= 1)

    def test_recheck_picks_up_a_lost_payment(self):
        p = self.initiate()
        self.at_gateway(p)
        r = self.post(f'/api/payments/admin/{p.pk}/recheck/', user=self.admin)
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['outcome'], r.json()['payment']['status']), ('applied', 'PAID'))

    def test_recheck_when_gateway_is_down_is_502_and_changes_nothing(self):
        p = self.initiate()
        self.at_gateway(p)
        self.gw.verify_down = True
        self.assertEqual(self.post(f'/api/payments/admin/{p.pk}/recheck/', user=self.admin).status_code, 502)
        self.assertEqual(self.fresh(p).status, 'INITIATED')

    def test_recheck_of_a_payment_that_never_reached_the_gateway_is_400(self):
        p = Payment.objects.create(order=self.order, reference='CBX-1', amount_expected=D('500.00'),
                                   expires_at=timezone.now() + timedelta(minutes=5))
        self.assertEqual(self.post(f'/api/payments/admin/{p.pk}/recheck/', user=self.admin).status_code, 400)

    def test_mark_refunded_once_only(self):
        late = self.late_payment()
        r = self.post(f'/api/payments/admin/{late.pk}/refunded/', {'note': 'sent via dashboard'}, self.admin)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['refund_status'], 'DONE')
        self.assertEqual(self.post(f'/api/payments/admin/{late.pk}/refunded/', {}, self.admin).status_code, 400)

    def test_cannot_mark_refunded_when_nothing_is_due(self):
        p = self.initiate()
        self.assertEqual(self.post(f'/api/payments/admin/{p.pk}/refunded/', {}, self.admin).status_code, 400)

    def test_customers_cannot_touch_admin_actions(self):
        late = self.late_payment()
        self.assertEqual(self.post(f'/api/payments/admin/{late.pk}/refunded/', {}, self.customer).status_code, 403)
        self.assertEqual(self.post(f'/api/payments/admin/{late.pk}/recheck/', {}, self.customer).status_code, 403)
        self.assertEqual(self.fresh(late).refund_status, 'DUE')


class OrderGuardApiTests(ApiBase):
    def review(self, order, action):
        return self.patch(f'/api/orders/admin/{order.pk}/review/', {'action': action}, self.admin)

    def test_unpaid_online_order_cannot_be_approved(self):
        r = self.review(self.order, 'approve')
        self.assertEqual(r.status_code, 400)
        self.assertIn('not been paid', r.json()['detail'])
        self.assertEqual(self.fresh(self.order).status, 'PENDING')
        self.assertEqual(self.fresh(self.product).stock_quantity, 10)

    def test_paid_online_order_can_be_approved_and_stock_is_deducted(self):
        self.paid()
        r = self.review(self.order, 'approve')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fresh(self.order).status, 'APPROVED')
        self.assertEqual(self.fresh(self.product).stock_quantity, 8)

    def test_pay_at_pickup_orders_are_unaffected(self):
        order, product = self.make_order(method='PAY_AT_PICKUP')
        self.assertEqual(self.review(order, 'approve').status_code, 200)
        self.assertEqual(self.fresh(product).stock_quantity, 8)

    def test_rejecting_a_paid_order_makes_a_full_refund_due(self):
        p = self.paid()
        self.assertEqual(self.review(self.order, 'reject').status_code, 200)
        p = self.fresh(p)
        self.assertEqual((self.fresh(self.order).status, p.refund_status, p.refund_amount),
                         ('REJECTED', 'DUE', D('500.00')))
        self.assertIn('rejected', p.refund_note.lower())

    def test_rejecting_an_unpaid_online_order_just_closes_the_checkout(self):
        p = self.initiate()
        self.assertEqual(self.review(self.order, 'reject').status_code, 200)
        p = self.fresh(p)
        self.assertEqual((p.status, p.refund_status), ('EXPIRED', 'NONE'))

    def test_customer_cancelling_a_paid_order_makes_a_full_refund_due(self):
        p = self.paid()
        r = self.post(f'/api/orders/{self.order.pk}/cancel/', user=self.customer)
        self.assertEqual(r.status_code, 200)
        p = self.fresh(p)
        self.assertEqual((self.fresh(self.order).status, p.refund_status, p.refund_amount),
                         ('CANCELLED', 'DUE', D('500.00')))
        self.assertEqual(r.json()['payment_status'], 'REFUND_DUE')

    def test_customer_cancelling_an_unpaid_order_closes_the_checkout(self):
        p = self.initiate()
        self.assertEqual(self.post(f'/api/orders/{self.order.pk}/cancel/', user=self.customer).status_code, 200)
        self.assertEqual(self.fresh(p).status, 'EXPIRED')

    def test_paid_order_auto_rejected_for_lack_of_stock_is_refunded(self):
        p = self.paid()
        Product.objects.filter(pk=self.product.pk).update(stock_quantity=0)
        r = self.review(self.order, 'approve')
        self.assertEqual(r.status_code, 400)
        p = self.fresh(p)
        self.assertEqual((self.fresh(self.order).status, p.refund_status, p.refund_amount),
                         ('REJECTED', 'DUE', D('500.00')))

    def test_order_payloads_carry_the_payment_state(self):
        def state():
            rows = self.get('/api/orders/', self.customer).json()
            rows = rows['results'] if isinstance(rows, dict) else rows
            return [r for r in rows if r['id'] == self.order.pk][0]
        self.assertEqual((state()['payment_method'], state()['payment_status']), ('ONLINE', 'UNPAID'))
        p = self.initiate()
        self.assertEqual(state()['payment_status'], 'AWAITING_PAYMENT')
        self.at_gateway(p)
        services.verify_and_apply(p)
        self.assertEqual(state()['payment_status'], 'PAID')
        self.post(f'/api/orders/{self.order.pk}/cancel/', user=self.customer)
        self.assertEqual(state()['payment_status'], 'REFUND_DUE')

    def test_pay_at_pickup_payloads_keep_working(self):
        order, _ = self.make_order(method='PAY_AT_PICKUP')
        r = self.get(f'/api/orders/{order.pk}/', self.customer).json()
        self.assertEqual((r['payment_method'], r['payment_status']), ('PAY_AT_PICKUP', 'PAY_AT_PICKUP'))

    def test_order_list_settles_expired_checkouts(self):
        p = self.initiate()
        self.expire_checkout(p)
        rows = self.get('/api/orders/', self.customer).json()
        rows = rows['results'] if isinstance(rows, dict) else rows
        row = [r for r in rows if r['id'] == self.order.pk][0]
        self.assertEqual(row['status'], 'CANCELLED')

    def test_admin_order_list_settles_expired_checkouts_too(self):
        p = self.initiate()
        self.expire_checkout(p)
        self.assertEqual(self.get('/api/orders/admin/', self.admin).status_code, 200)
        self.assertEqual(self.fresh(self.order).status, 'CANCELLED')


class GatewayCheckApiTests(ApiBase):
    URL = '/api/payments/admin/gateway-check/'

    def test_admin_only(self):
        self.assertEqual(self.get(self.URL).status_code, 401)
        self.assertEqual(self.get(self.URL, self.customer).status_code, 403)

    @override_settings(MONNIFY_BASE_URL='https://sandbox.monnify.com',
                       MONNIFY_API_KEY='MK_TEST_ABCDEFGHIJ', MONNIFY_SECRET_KEY='S' * 32,
                       MONNIFY_CONTRACT_CODE='1234567890')
    def test_reports_safe_facts_and_never_the_secret(self):
        r = self.get(self.URL, self.admin)
        d = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(d['ok'])
        self.assertEqual((d['environment'], d['api_key_prefix'], d['api_key_length'],
                          d['secret_key_length'], d['contract_code_set']),
                         ('sandbox', 'MK_TEST_', 18, 32, True))
        body = r.content.decode()
        self.assertNotIn('S' * 32, body)
        self.assertNotIn('MK_TEST_ABCDEFGHIJ', body)  # only the 8-character prefix is shown

    def test_wrong_keys_are_reported_not_hidden(self):
        self.gw.credentials_ok = False
        d = self.get(self.URL, self.admin).json()
        self.assertFalse(d['ok'])
        self.assertIn('login failed', d['detail'].lower())

    @override_settings(MONNIFY_BASE_URL='https://api.monnify.com')
    def test_live_address_is_labelled_live(self):
        self.assertEqual(self.get(self.URL, self.admin).json()['environment'], 'live')

    def test_unconfigured_gateway_is_reported(self):
        gw_module.set_gateway(None)  # the real gateway, with no keys
        with self.settings(MONNIFY_API_KEY='', MONNIFY_SECRET_KEY='', MONNIFY_CONTRACT_CODE=''):
            d = self.get(self.URL, self.admin).json()
        self.assertFalse(d['ok'])
        self.assertIn('not configured', d['detail'])
