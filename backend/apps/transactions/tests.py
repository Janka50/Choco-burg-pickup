from datetime import timedelta
from decimal import Decimal as D

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.orders.models import Order, OrderItem
from apps.payments.models import Payment
from apps.pos.models import POSSale, POSSession
from apps.products.models import Product
from apps.users.models import User

ADMIN_URL = '/api/transactions/admin/'
MINE_URL = '/api/transactions/'


class TransactionHistoryWithPaymentsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('a@test.com', 'pw12345!', role='admin')
        self.customer = User.objects.create_user('c@test.com', 'pw12345!')
        self.product = Product.objects.create(name='Choco Bar', price=D('250.00'), stock_quantity=50)

    # ── helpers ──────────────────────────────────────────────────────────
    def order(self, total='500.00', method='ONLINE', status='PENDING', user=None):
        order = Order.objects.create(user=user or self.customer, total_price=D(total),
                                     payment_method=method, status=status)
        OrderItem.objects.create(order=order, product=self.product, product_name='Choco Bar',
                                 quantity=2, price_snapshot=D('250.00'))
        return order

    def payment(self, order, status='PAID', issue='', received=None, refund='NONE', refund_amount='0.00',
                expires_in=30):
        received = order.total_price if received is None else D(received)
        n = Payment.objects.count() + 1
        return Payment.objects.create(
            order=order, reference=f'CB{order.pk}-T{n}', gateway_reference=f'MNFY|{n}',
            status=status, issue=issue, amount_expected=order.total_price,
            amount_received=received if status == 'PAID' else D('0.00'),
            refund_status=refund, refund_amount=D(refund_amount),
            expires_at=timezone.now() + timedelta(minutes=expires_in),
        )

    def sale(self, total='300.00', method='CASH', voided=False):
        session = POSSession.objects.create(cashier=self.admin)
        return POSSale.objects.create(
            session=session, cashier=self.admin, payment_method=method,
            total_amount=D(total), amount_paid=D(total), change_given=D('0.00'), is_voided=voided)

    def api(self, url, user):
        c = APIClient()
        c.force_authenticate(user)
        return c.get(url, secure=True)

    def admin_list(self, query=''):
        r = self.api(ADMIN_URL + query, self.admin)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def record(self, data, order):
        return [x for x in data['results'] if x['key'] == f'order-{order.pk}'][0]

    # ── records ──────────────────────────────────────────────────────────
    def test_paid_online_order_shows_method_status_and_amount(self):
        o = self.order()
        self.payment(o)
        r = self.record(self.admin_list(), o)
        self.assertEqual((r['payment_method'], r['payment_status'], r['amount_paid']),
                         ('ONLINE', 'PAID', '500.00'))

    def test_pay_at_pickup_orders_keep_their_old_meaning(self):
        pending = self.order(method='PAY_AT_PICKUP')
        done = self.order(method='PAY_AT_PICKUP', status='COMPLETED')
        data = self.admin_list()
        a, b = self.record(data, pending), self.record(data, done)
        self.assertEqual((a['payment_method'], a['payment_status'], a['amount_paid']),
                         ('PAY_AT_PICKUP', 'PAY_AT_PICKUP', None))
        self.assertEqual((b['payment_status'], b['amount_paid']), ('PAID', '500.00'))

    def test_unpaid_and_waiting_online_orders(self):
        unpaid, waiting = self.order(), self.order()
        self.payment(waiting, status='INITIATED')
        data = self.admin_list()
        self.assertEqual(self.record(data, unpaid)['payment_status'], 'UNPAID')
        self.assertIsNone(self.record(data, unpaid)['amount_paid'])
        self.assertEqual(self.record(data, waiting)['payment_status'], 'AWAITING_PAYMENT')

    def test_cancelled_order_with_refund_due_is_flagged(self):
        o = self.order(status='CANCELLED')
        self.payment(o, refund='DUE', refund_amount='500.00')
        self.assertEqual(self.record(self.admin_list(), o)['payment_status'], 'REFUND_DUE')

    # ── revenue ──────────────────────────────────────────────────────────
    def test_revenue_counts_online_money_as_soon_as_it_is_in(self):
        pickup_done = self.order(total='1000.00', method='PAY_AT_PICKUP', status='COMPLETED')
        online_paid = self.order(total='500.00')            # paid, still waiting to be approved
        self.payment(online_paid)
        self.sale(total='300.00')
        s = self.admin_list()['summary']
        self.assertEqual(s['revenue'], '1800.00')
        self.assertEqual(s['online_orders'], {'count': 2, 'total': '1500.00'})
        self.assertEqual(s['paid_online'], {'count': 1, 'total': '500.00'})
        self.assertEqual(s['pickup_orders'], {'count': 1, 'total': '1000.00'})
        self.assertEqual(s['pos_sales'], {'count': 1, 'total': '300.00'})
        self.assertIsNotNone(pickup_done)

    def test_revenue_never_counts_refunded_cancelled_or_unpaid_money(self):
        cancelled = self.order(status='CANCELLED')
        self.payment(cancelled, refund='DUE', refund_amount='500.00')
        self.order()                                          # unpaid online, pending
        self.order(method='PAY_AT_PICKUP', status='REJECTED')
        self.order(method='PAY_AT_PICKUP')                    # not yet collected
        self.sale(voided=True)
        s = self.admin_list()['summary']
        self.assertEqual(s['revenue'], '0.00')
        self.assertEqual(s['refunds_due'], {'count': 1, 'total': '500.00'})

    def test_overpaid_order_counts_only_the_order_total(self):
        o = self.order()
        self.payment(o, issue='OVERPAID', received='650.00', refund='DUE', refund_amount='150.00')
        s = self.admin_list()['summary']
        self.assertEqual(s['revenue'], '500.00')
        self.assertEqual(s['refunds_due'], {'count': 1, 'total': '150.00'})

    def test_late_or_duplicate_payments_do_not_count_as_revenue(self):
        o = self.order(status='CANCELLED')
        self.payment(o, issue='LATE_PAYMENT', refund='DUE', refund_amount='500.00')
        self.assertEqual(self.admin_list()['summary']['revenue'], '0.00')

    def test_refund_totals_follow_the_filters(self):
        o = self.order(status='CANCELLED')
        self.payment(o, refund='DUE', refund_amount='500.00')
        self.sale()
        self.assertEqual(self.admin_list('?type=POS_SALE')['summary']['refunds_due']['count'], 0)
        self.assertEqual(self.admin_list()['summary']['refunds_due']['count'], 1)

    # ── filters ──────────────────────────────────────────────────────────
    def test_payment_method_filter_separates_online_pickup_and_pos(self):
        online, pickup = self.order(), self.order(method='PAY_AT_PICKUP')
        self.sale(method='CASH')
        keys = lambda q: {x['key'] for x in self.admin_list(q)['results']}
        self.assertEqual(keys('?payment_method=ONLINE'), {f'order-{online.pk}'})
        self.assertEqual(keys('?payment_method=PAY_AT_PICKUP'), {f'order-{pickup.pk}'})
        self.assertEqual(len(keys('?payment_method=CASH')), 1)
        self.assertEqual(len(keys('')), 3)

    def test_unknown_payment_method_is_still_rejected(self):
        self.assertEqual(self.api(ADMIN_URL + '?payment_method=BITCOIN', self.admin).status_code, 400)

    # ── customer view and export ─────────────────────────────────────────
    def test_customer_sees_payment_fields_for_their_own_orders_only(self):
        mine = self.order()
        self.payment(mine)
        other = User.objects.create_user('o@test.com', 'pw12345!')
        self.order(user=other)
        data = self.api(MINE_URL, self.customer).json()
        self.assertEqual(data['count'], 1)
        r = data['results'][0]
        self.assertEqual((r['payment_method'], r['payment_status'], r['amount_paid']),
                         ('ONLINE', 'PAID', '500.00'))

    def test_csv_export_carries_online_payment_columns(self):
        o = self.order()
        self.payment(o)
        r = self.api(ADMIN_URL + 'export/', self.admin)
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn('ONLINE', body)
        self.assertIn('PAID', body)

    def test_admin_only_endpoints_still_block_customers(self):
        self.assertEqual(self.api(ADMIN_URL, self.customer).status_code, 403)
        self.assertEqual(self.api(ADMIN_URL + 'export/', self.customer).status_code, 403)
