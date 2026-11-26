from django.utils import timezone
from rest_framework import serializers

from . import rules
from .models import Payment, PaymentEvent


class CustomerPaymentSerializer(serializers.ModelSerializer):
    """What a customer may see about their own payment."""
    checkout_url = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = ('id', 'reference', 'status', 'amount_expected', 'amount_received',
                  'refund_status', 'refund_amount', 'checkout_url', 'expires_at',
                  'paid_at', 'created_at')

    def get_checkout_url(self, obj):
        open_now = obj.status == rules.INITIATED and obj.expires_at > timezone.now()
        return obj.checkout_url if open_now else ''


class PaymentEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentEvent
        fields = ('id', 'source', 'event_type', 'gateway_reference',
                  'signature_valid', 'note', 'created_at')


class AdminPaymentSerializer(serializers.ModelSerializer):
    order_reference = serializers.SerializerMethodField()
    order_status = serializers.CharField(source='order.status', read_only=True)
    order_total = serializers.DecimalField(source='order.total_price', max_digits=12,
                                           decimal_places=2, read_only=True)
    customer = serializers.CharField(source='order.user.email', read_only=True)

    class Meta:
        model = Payment
        fields = ('id', 'order', 'order_reference', 'order_status', 'order_total', 'customer',
                  'reference', 'gateway_reference', 'status', 'issue', 'amount_expected',
                  'amount_received', 'method_used', 'refund_status', 'refund_amount',
                  'refund_note', 'refunded_at', 'expires_at', 'paid_at',
                  'last_verified_at', 'created_at')

    def get_order_reference(self, obj):
        return f"ORD-{obj.order_id:06d}"


class AdminPaymentDetailSerializer(AdminPaymentSerializer):
    events = serializers.SerializerMethodField()

    class Meta(AdminPaymentSerializer.Meta):
        fields = AdminPaymentSerializer.Meta.fields + ('events',)

    def get_events(self, obj):
        return PaymentEventSerializer(obj.events.all()[:30], many=True).data
