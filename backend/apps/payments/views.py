import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.orders.models import Order
from apps.users.permissions import IsAdminUser

from . import rules, services
from .gateway import GatewayError, get_gateway
from .models import Payment
from .serializers import (
    AdminPaymentDetailSerializer, AdminPaymentSerializer, CustomerPaymentSerializer,
)

logger = logging.getLogger(__name__)

VERIFY_EVERY_SECONDS = 15   # how often a polling screen may trigger a gateway check


def _money(value):
    return f"{Decimal(value or 0):.2f}"


def _paging(params, default=30, maximum=100):
    def to_int(name, fallback):
        try:
            return int(params.get(name, fallback))
        except (TypeError, ValueError):
            return fallback
    return min(max(to_int('limit', default), 1), maximum), max(to_int('offset', 0), 0)


class PaymentConfigView(APIView):
    """Tells the app whether to offer online payment."""
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        return Response({
            'online_payments_enabled': bool(settings.ONLINE_PAYMENTS_ENABLED),
            'expiry_minutes': settings.PAYMENT_EXPIRY_MINUTES,
        })


class InitiatePaymentView(APIView):
    """Customer: start (or resume) paying for one of their own orders."""
    permission_classes = (IsAuthenticated,)

    def post(self, request, order_id):
        try:
            payment = services.initiate_payment(order_id, request.user)
        except services.PaymentError as exc:
            return Response({'detail': str(exc)}, status=400)
        return Response(CustomerPaymentSerializer(payment).data)


class PaymentStatusView(APIView):
    """
    The 'confirming payment' screen polls this. If the latest checkout is still
    waiting, we ask the gateway ourselves (at most every 15 seconds), so a lost
    webhook can never leave a paid order looking unpaid.
    """
    permission_classes = (IsAuthenticated,)
    throttle_classes = ()   # polling must not be rate-limited; the gateway check is

    def get(self, request, order_id):
        order = Order.objects.filter(pk=order_id).first()
        if order is None or (order.user_id != request.user.id and request.user.role != 'admin'):
            return Response({'detail': 'Order not found.'}, status=404)

        latest = order.payments.order_by('-created_at').first()
        if latest and latest.status == rules.INITIATED and latest.gateway_reference:
            cutoff = timezone.now() - timedelta(seconds=VERIFY_EVERY_SECONDS)
            if latest.last_verified_at is None or latest.last_verified_at < cutoff:
                try:
                    services.verify_and_apply(latest)
                except GatewayError:
                    pass   # gateway unreachable: report "still waiting" and try again next poll
                except Exception:
                    logger.exception("Payment status check failed for order %s", order_id)

        services.run_expiry_safely(limit=5)
        order.refresh_from_db()
        latest = order.payments.order_by('-created_at').first()
        state = services.order_payment_status(order)
        return Response({
            'order_id': order.id,
            'order_reference': f"ORD-{order.id:06d}",
            'order_status': order.status,
            'payment_method': order.payment_method,
            'payment_status': state,
            'paid': state == 'PAID',
            'payment': CustomerPaymentSerializer(latest).data if latest else None,
        })


class MonnifyWebhookView(APIView):
    """
    Monnify calls this when a payment completes. No login (Monnify is not a user),
    no rate limit (a limit could drop a real payment notice), and it works even
    if online payments are switched off, because money may already have moved.
    The body is only trusted after its signature and a direct gateway check.
    """
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = ()

    def post(self, request):
        raw_body = request.body
        signature = request.headers.get('monnify-signature', '')
        outcome = services.handle_webhook(raw_body, signature)
        code = {'rejected': 401, 'retry': 503}.get(outcome.kind, 200)
        return Response({'status': outcome.kind}, status=code)


# ── admin ────────────────────────────────────────────────────────────────────

class AdminPaymentListView(APIView):
    """Admin: payments, with a 'needs attention' filter and totals."""
    permission_classes = (IsAdminUser,)

    def get(self, request):
        services.run_expiry_safely()
        p = request.query_params
        qs = Payment.objects.select_related('order__user')

        if p.get('attention') in ('1', 'true', 'True'):
            qs = qs.filter(Q(refund_status=rules.REFUND_DUE)
                           | Q(issue__in=[rules.UNDERPAID, rules.REVERSED]))
        status = (p.get('status') or '').upper()
        if status in Payment.Status.values:
            qs = qs.filter(status=status)
        refund = (p.get('refund_status') or '').upper()
        if refund in Payment.RefundStatus.values:
            qs = qs.filter(refund_status=refund)
        q = (p.get('q') or '').strip()[:100]
        if q:
            cond = (Q(reference__icontains=q) | Q(gateway_reference__icontains=q)
                    | Q(order__user__email__icontains=q))
            digits = q.upper().removeprefix('ORD-')
            if digits.isdigit():
                cond |= Q(order_id=int(digits))
            qs = qs.filter(cond)

        limit, offset = _paging(p)
        due = Payment.objects.filter(refund_status=rules.REFUND_DUE).aggregate(
            n=Count('id'), total=Sum('refund_amount'))
        return Response({
            'count': qs.count(), 'limit': limit, 'offset': offset,
            'summary': {
                'refunds_due': due['n'],
                'refunds_due_total': _money(due['total']),
                'underpaid': Payment.objects.filter(issue=rules.UNDERPAID).count(),
                'reversed': Payment.objects.filter(issue=rules.REVERSED).count(),
            },
            'results': AdminPaymentSerializer(qs[offset:offset + limit], many=True).data,
        })


class AdminPaymentDetailView(APIView):
    permission_classes = (IsAdminUser,)

    def get(self, request, pk):
        payment = get_object_or_404(Payment.objects.select_related('order__user'), pk=pk)
        return Response(AdminPaymentDetailSerializer(payment).data)


class AdminPaymentRecheckView(APIView):
    """Admin: ask the gateway about this payment right now."""
    permission_classes = (IsAdminUser,)

    def post(self, request, pk):
        payment = get_object_or_404(Payment, pk=pk)
        if not payment.gateway_reference:
            return Response({'detail': 'This payment never reached the gateway, so there is nothing to check.'},
                            status=400)
        try:
            payment, outcome = services.verify_and_apply(payment)
        except GatewayError:
            return Response({'detail': 'Could not reach the payment gateway. Try again shortly.'}, status=502)
        payment = Payment.objects.select_related('order__user').get(pk=payment.pk)
        return Response({'outcome': outcome, 'payment': AdminPaymentSerializer(payment).data})


class AdminPaymentRefundedView(APIView):
    """Admin: confirm a refund was sent (from the gateway dashboard)."""
    permission_classes = (IsAdminUser,)

    def post(self, request, pk):
        get_object_or_404(Payment, pk=pk)
        note = str(request.data.get('note', ''))[:300]
        try:
            payment = services.mark_refunded(pk, note)
        except services.PaymentError as exc:
            return Response({'detail': str(exc)}, status=400)
        payment = Payment.objects.select_related('order__user').get(pk=payment.pk)
        return Response(AdminPaymentSerializer(payment).data)


class AdminGatewayCheckView(APIView):
    """
    Admin: can this server log in to the payment gateway with the keys it has?
    Shows only non-secret facts (never the secret key), so a wrong or mangled
    setting can be spotted from the Sales screen.
    """
    permission_classes = (IsAdminUser,)

    def get(self, request):
        api_key = settings.MONNIFY_API_KEY or ''
        secret = settings.MONNIFY_SECRET_KEY or ''
        info = {
            'online_payments_enabled': bool(settings.ONLINE_PAYMENTS_ENABLED),
            'environment': 'sandbox' if 'sandbox' in (settings.MONNIFY_BASE_URL or '') else 'live',
            'api_key_prefix': api_key[:8],
            'api_key_length': len(api_key),
            'secret_key_length': len(secret),
            'contract_code_set': bool(settings.MONNIFY_CONTRACT_CODE),
            'redirect_url': settings.PAYMENT_REDIRECT_URL,
        }
        try:
            get_gateway().check_credentials()
            info.update(ok=True, detail='Logged in to the payment gateway.')
        except GatewayError as exc:
            info.update(ok=False, detail=str(exc))
        return Response(info)
