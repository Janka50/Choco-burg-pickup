"""
Database side of payments. Every state change happens inside a transaction with
the order and the payment rows locked, and the decision itself comes from
rules.py. Nothing here trusts the browser or a webhook's own numbers: amounts
always come from our database and from a server-to-server verification call.
"""
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.orders.models import Order

from . import rules
from .gateway import GatewayError, get_gateway
from .models import Payment, PaymentEvent

logger = logging.getLogger(__name__)

HANDLED_EVENTS = ('SUCCESSFUL_TRANSACTION', 'FAILED_TRANSACTION')

REFUND_REASONS = {
    rules.LATE_PAYMENT: 'Paid after the order was cancelled, rejected or expired.',
    rules.DUPLICATE_PAYMENT: 'The order had already been paid by another payment.',
    rules.OVERPAID: 'The customer paid more than the order total (excess to refund).',
    rules.UNDERPAID: 'Only part of the order total was received.',
}


class PaymentError(Exception):
    """A problem we can explain to the customer or admin in plain words."""


@dataclass
class WebhookOutcome:
    kind: str      # 'rejected' | 'ignored' | 'processed' | 'retry'
    detail: str = ''


# ── helpers ──────────────────────────────────────────────────────────────────

def _log(payment, source, *, event_type='', gateway_reference='', signature_valid=None,
         payload=None, note=''):
    safe = json.loads(json.dumps(payload or {}, default=str))  # JSON-safe whatever it holds
    return PaymentEvent.objects.create(
        payment=payment, source=source, event_type=event_type[:60],
        gateway_reference=(gateway_reference or '')[:100],
        signature_valid=signature_valid, payload=safe, note=note,
    )


def _state(payment):
    return rules.State(payment.status, payment.issue, payment.amount_received,
                       payment.refund_status, payment.refund_amount)


def _write(payment, decision, *, method='', verified=True):
    now = timezone.now()
    payment.status = decision.status
    payment.issue = decision.issue
    payment.amount_received = decision.amount_received
    payment.refund_status = decision.refund_status
    payment.refund_amount = decision.refund_amount
    if method:
        payment.method_used = method[:30]
    if verified:
        payment.last_verified_at = now
    if decision.status == rules.PAID and payment.paid_at is None:
        payment.paid_at = now
    if decision.refund_status == rules.REFUND_DUE and not payment.refund_note:
        payment.refund_note = REFUND_REASONS.get(decision.issue, decision.note)
    payment.save()


def order_is_paid(order):
    """True when some payment's money counts towards this order."""
    return order.payments.filter(status=rules.PAID, issue__in=rules.APPLIED_ISSUES).exists()


# ── starting a payment ───────────────────────────────────────────────────────

def initiate_payment(order_id, user):
    """
    Create (or reuse) a checkout for an order the user owns. The amount always
    comes from the order in our database. The order stays locked while we talk to
    the gateway, so two quick clicks cannot create two checkouts.
    """
    if not settings.ONLINE_PAYMENTS_ENABLED:
        raise PaymentError("Online payment is not available right now.")

    failure = None
    with transaction.atomic():
        try:
            order = Order.objects.select_for_update().get(pk=order_id, user=user)
        except Order.DoesNotExist:
            raise PaymentError("Order not found.")
        if order.status != Order.Status.PENDING:
            raise PaymentError("This order can no longer be paid.")
        if order_is_paid(order):
            raise PaymentError("This order has already been paid.")

        now = timezone.now()
        reusable = (order.payments.filter(status=rules.INITIATED, expires_at__gt=now)
                    .exclude(checkout_url='').first())
        if reusable:
            return reusable

        if order.payment_method != Order.PaymentMethod.ONLINE:
            order.payment_method = Order.PaymentMethod.ONLINE
            order.save(update_fields=['payment_method', 'updated_at'])

        payment = Payment.objects.create(
            order=order,
            reference=f"CB{order.id}-{uuid.uuid4().hex[:12]}",
            amount_expected=order.total_price,
            expires_at=now + timedelta(minutes=settings.PAYMENT_EXPIRY_MINUTES),
        )
        redirect = settings.PAYMENT_REDIRECT_URL
        redirect += ('&' if '?' in redirect else '?') + f"order={order.id}"
        try:
            result = get_gateway().initialize(
                reference=payment.reference,
                amount=order.total_price,
                customer_name=(order.user.get_full_name() or order.user.email),
                customer_email=order.user.email,
                description=f"Chocoburg order ORD-{order.id:06d}",
                redirect_url=redirect,
            )
        except GatewayError as exc:
            payment.status = rules.FAILED
            payment.save(update_fields=['status', 'updated_at'])
            _log(payment, PaymentEvent.Source.SYSTEM, note=f"could not start checkout: {exc}")
            failure = exc
        else:
            payment.gateway_reference = result.gateway_reference
            payment.checkout_url = result.checkout_url
            payment.save(update_fields=['gateway_reference', 'checkout_url', 'updated_at'])
            _log(payment, PaymentEvent.Source.SYSTEM, gateway_reference=result.gateway_reference,
                 note='checkout created')

    if failure:  # raised after the transaction so the FAILED record is kept
        raise PaymentError("We could not start the payment. Please try again, or choose pay at pickup.")
    return payment


# ── applying what the gateway says ───────────────────────────────────────────

def apply_gateway_result(payment_id, result, *, source, event_type='', payload=None):
    """
    Apply a verified gateway answer to a payment. Safe to call any number of
    times with the same answer. Returns (payment, outcome) where outcome is
    'applied' or 'mismatch'.
    """
    with transaction.atomic():
        order_id = Payment.objects.values_list('order_id', flat=True).get(pk=payment_id)
        order = Order.objects.select_for_update().get(pk=order_id)      # lock order first,
        payment = Payment.objects.select_for_update().get(pk=payment_id)  # then payment

        if ((result.payment_reference and result.payment_reference != payment.reference)
                or (payment.gateway_reference and result.gateway_reference
                    and result.gateway_reference != payment.gateway_reference)):
            _log(payment, source, event_type=event_type, gateway_reference=result.gateway_reference,
                 payload=payload or result.raw, note='reference mismatch: answer ignored')
            return payment, 'mismatch'

        other_applied = (Payment.objects
                         .filter(order=order, status=rules.PAID, issue__in=rules.APPLIED_ISSUES)
                         .exclude(pk=payment.pk).exists())
        decision = rules.decide(
            state=_state(payment), expected=payment.amount_expected,
            gw_status=result.status, gw_paid=result.amount_paid,
            order_status=order.status, other_applied=other_applied,
        )
        if not payment.gateway_reference and result.gateway_reference:
            payment.gateway_reference = result.gateway_reference
        _write(payment, decision, method=result.method)
        _log(payment, source, event_type=event_type, gateway_reference=result.gateway_reference,
             payload=payload or result.raw,
             note=f"gateway={result.status} paid={result.amount_paid} -> {decision.status}/{decision.issue or 'ok'}: {decision.note}")
        return payment, 'applied'


def verify_and_apply(payment, *, source=PaymentEvent.Source.VERIFY, event_type='', payload=None):
    """Ask the gateway directly, then apply. Raises GatewayError if it cannot be reached."""
    if not payment.gateway_reference:
        raise GatewayError("This payment has no gateway reference yet.")
    result = get_gateway().verify(payment.gateway_reference)
    return apply_gateway_result(payment.pk, result, source=source, event_type=event_type, payload=payload)


def handle_webhook(raw_body, signature):
    """Process a webhook. Never trusts the body's own numbers: it re-checks with the gateway."""
    try:
        gateway = get_gateway()
    except GatewayError as exc:
        _log(None, PaymentEvent.Source.WEBHOOK, signature_valid=False,
             payload={'raw': raw_body[:2000].decode('utf-8', 'replace')}, note=f"not configured: {exc}")
        return WebhookOutcome('rejected', 'gateway not configured')

    if not gateway.verify_signature(raw_body, signature):
        _log(None, PaymentEvent.Source.WEBHOOK, signature_valid=False,
             payload={'raw': raw_body[:2000].decode('utf-8', 'replace')}, note='invalid signature')
        return WebhookOutcome('rejected', 'invalid signature')

    try:
        body = gateway.parse_webhook(raw_body)
    except GatewayError as exc:
        _log(None, PaymentEvent.Source.WEBHOOK, signature_valid=True,
             payload={'raw': raw_body[:2000].decode('utf-8', 'replace')}, note=str(exc))
        return WebhookOutcome('ignored', 'unreadable body')

    event_type, data = body['eventType'], body['eventData']
    gw_ref = str(data.get('transactionReference') or '')
    pay_ref = str(data.get('paymentReference') or '')

    if event_type not in HANDLED_EVENTS:
        _log(None, PaymentEvent.Source.WEBHOOK, event_type=event_type, gateway_reference=gw_ref,
             signature_valid=True, payload=body, note='event type not handled')
        return WebhookOutcome('ignored', 'event type not handled')

    lookup = Q()
    if gw_ref:
        lookup |= Q(gateway_reference=gw_ref)
    if pay_ref:
        lookup |= Q(reference=pay_ref)
    payment = Payment.objects.filter(lookup).first() if lookup else None
    if payment is None:
        _log(None, PaymentEvent.Source.WEBHOOK, event_type=event_type, gateway_reference=gw_ref,
             signature_valid=True, payload=body, note='no matching payment')
        return WebhookOutcome('ignored', 'no matching payment')

    try:
        result = gateway.verify(payment.gateway_reference or gw_ref)
    except GatewayError as exc:
        _log(payment, PaymentEvent.Source.WEBHOOK, event_type=event_type, gateway_reference=gw_ref,
             signature_valid=True, payload=body, note=f"could not verify with gateway; asking for a retry: {exc}")
        return WebhookOutcome('retry', 'could not verify with the gateway')

    apply_gateway_result(payment.pk, result, source=PaymentEvent.Source.WEBHOOK,
                         event_type=event_type, payload=body)
    return WebhookOutcome('processed')


# ── closing, expiring and refunding ──────────────────────────────────────────

def close_order_payments(order_id, reason=''):
    """Call when an order is cancelled or rejected: settles what each payment owes."""
    with transaction.atomic():
        Order.objects.select_for_update().get(pk=order_id)
        for payment in Payment.objects.select_for_update().filter(order_id=order_id):
            decision = rules.decide_on_order_closed(_state(payment))
            before = (payment.status, payment.refund_status, payment.refund_amount)
            _write(payment, decision, verified=False)
            if before != (payment.status, payment.refund_status, payment.refund_amount):
                if reason and payment.refund_status == rules.REFUND_DUE:
                    payment.refund_note = reason
                    payment.save(update_fields=['refund_note', 'updated_at'])
                _log(payment, PaymentEvent.Source.SYSTEM, note=f"order closed: {decision.note}")


def expire_due_payments(now=None, limit=50):
    """
    Settle checkouts that ran out of time. A payment that actually succeeded
    (lost webhook) is picked up first; only genuinely unpaid ones expire, and
    their still-pending online order is cancelled. Returns how many were expired.
    """
    now = now or timezone.now()
    expired = 0
    due = list(Payment.objects.filter(status=rules.INITIATED, expires_at__lte=now)[:limit])
    for payment in due:
        if payment.gateway_reference:
            try:
                verify_and_apply(payment)
            except GatewayError:
                continue  # cannot check right now: leave it for the next run, never guess
        payment.refresh_from_db()
        if payment.status != rules.INITIATED:
            continue
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=payment.order_id)
            payment = Payment.objects.select_for_update().get(pk=payment.pk)
            if payment.status != rules.INITIATED:
                continue
            decision = rules.decide_on_order_closed(_state(payment))
            _write(payment, decision, verified=False)
            _log(payment, PaymentEvent.Source.SYSTEM, note='checkout expired')
            alive = order.payments.filter(status=rules.INITIATED, expires_at__gt=now).exists()
            if (order.status == Order.Status.PENDING
                    and order.payment_method == Order.PaymentMethod.ONLINE
                    and not order_is_paid(order) and not alive):
                order.status = Order.Status.CANCELLED
                order.save(update_fields=['status', 'updated_at'])
            expired += 1
    return expired


def mark_refunded(payment_id, note=''):
    """Admin confirms the refund was sent (manually, from the gateway dashboard)."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.refund_status != rules.REFUND_DUE:
            raise PaymentError("No refund is due on this payment.")
        payment.refund_status = rules.REFUND_DONE
        payment.refunded_at = timezone.now()
        if note:
            payment.refund_note = (payment.refund_note + ' | ' if payment.refund_note else '') + note
        payment.save()
        _log(payment, PaymentEvent.Source.SYSTEM, note=f"refund marked done: {note}")
        return payment


# ── what the screens need ────────────────────────────────────────────────────

def order_payment_status(order):
    """
    One word for the customer and admin screens:
    PAY_AT_PICKUP, AWAITING_PAYMENT, PAID, UNPAID, REFUND_DUE, REFUNDED,
    PAYMENT_REVERSED or NOT_REQUIRED.
    """
    closed = order.status in rules.ORDER_CLOSED
    if order.payment_method != Order.PaymentMethod.ONLINE:
        if order.status == Order.Status.COMPLETED:
            return 'PAID'
        return 'NOT_REQUIRED' if closed else 'PAY_AT_PICKUP'

    payments = list(order.payments.all())
    now = timezone.now()
    if any(p.refund_status == rules.REFUND_DUE for p in payments):
        return 'REFUND_DUE'
    if closed and any(p.refund_status == rules.REFUND_DONE for p in payments):
        return 'REFUNDED'
    if any(p.status == rules.PAID and p.issue in rules.APPLIED_ISSUES for p in payments):
        return 'PAID'
    if any(p.issue == rules.REVERSED for p in payments):
        return 'PAYMENT_REVERSED'
    if any(p.status == rules.INITIATED and p.expires_at > now for p in payments):
        return 'AWAITING_PAYMENT'
    return 'NOT_REQUIRED' if closed else 'UNPAID'


def run_expiry_safely(limit=10):
    """
    There is no background scheduler, so screens that list orders or payments
    call this first. It must never break the page it is called from.
    """
    try:
        return expire_due_payments(limit=limit)
    except Exception:
        logger.exception("Expiring due payments failed")
        return 0
