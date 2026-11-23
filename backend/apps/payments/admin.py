from django.contrib import admin

from .models import Payment, PaymentEvent


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ('reference', 'order', 'status', 'issue', 'amount_expected',
                    'amount_received', 'refund_status', 'created_at')
    list_filter = ('status', 'issue', 'refund_status')
    search_fields = ('reference', 'gateway_reference', 'order__user__email')
    readonly_fields = ('created_at', 'updated_at')


@admin.register(PaymentEvent)
class PaymentEventAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'source', 'event_type', 'gateway_reference', 'signature_valid')
    list_filter = ('source', 'signature_valid')
    search_fields = ('gateway_reference',)
