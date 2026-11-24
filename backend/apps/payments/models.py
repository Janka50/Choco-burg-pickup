from django.db import models


class Payment(models.Model):
    """
    One attempt to pay for one online order. An order can have several
    attempts (retries, expired checkouts); only the money actually received
    counts. Payments are never deleted or edited after the fact: problems are
    recorded in `issue` / `refund_status` so nothing is silently lost.
    """

    class Status(models.TextChoices):
        INITIATED = 'INITIATED', 'Awaiting payment'
        PAID = 'PAID', 'Paid'
        FAILED = 'FAILED', 'Failed'
        EXPIRED = 'EXPIRED', 'Expired'

    class Issue(models.TextChoices):
        NONE = '', 'None'
        UNDERPAID = 'UNDERPAID', 'Less than the order total was received'
        OVERPAID = 'OVERPAID', 'More than the order total was received'
        LATE_PAYMENT = 'LATE_PAYMENT', 'Paid after the order was cancelled/expired/rejected'
        DUPLICATE_PAYMENT = 'DUPLICATE_PAYMENT', 'Order was already paid by another payment'
        REVERSED = 'REVERSED', 'Payment was reversed by the gateway'

    class RefundStatus(models.TextChoices):
        NONE = 'NONE', 'No refund needed'
        DUE = 'DUE', 'Refund due'
        DONE = 'DONE', 'Refunded'

    order = models.ForeignKey(
        'orders.Order', on_delete=models.PROTECT, related_name='payments',
    )
    gateway = models.CharField(max_length=20, default='monnify')
    reference = models.CharField(max_length=64, unique=True)  # ours, sent to the gateway
    gateway_reference = models.CharField(
        max_length=100, unique=True, null=True, blank=True,
    )  # the gateway's own transaction reference
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.INITIATED,
    )
    issue = models.CharField(
        max_length=20, choices=Issue.choices, blank=True, default=Issue.NONE,
    )
    amount_expected = models.DecimalField(max_digits=12, decimal_places=2)
    amount_received = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    method_used = models.CharField(max_length=30, blank=True)  # card, transfer, USSD...
    checkout_url = models.TextField(blank=True)
    expires_at = models.DateTimeField()
    paid_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)

    refund_status = models.CharField(
        max_length=8, choices=RefundStatus.choices, default=RefundStatus.NONE,
    )
    refund_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    refund_note = models.TextField(blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'expires_at']),
            models.Index(fields=['refund_status']),
        ]

    def __str__(self):
        return f"{self.reference} ({self.status}) order #{self.order_id}"


class PaymentEvent(models.Model):
    """Audit log: every webhook and verification we receive, valid or not."""

    class Source(models.TextChoices):
        WEBHOOK = 'WEBHOOK', 'Webhook'
        VERIFY = 'VERIFY', 'Verification call'
        SYSTEM = 'SYSTEM', 'System action'

    payment = models.ForeignKey(
        Payment, on_delete=models.SET_NULL, null=True, blank=True, related_name='events',
    )
    source = models.CharField(max_length=10, choices=Source.choices)
    event_type = models.CharField(max_length=60, blank=True)
    gateway_reference = models.CharField(max_length=100, blank=True)
    signature_valid = models.BooleanField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.source} {self.event_type} {self.gateway_reference}"
