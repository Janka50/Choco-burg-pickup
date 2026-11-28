from django.urls import path

from .views import (
    AdminGatewayCheckView, AdminPaymentDetailView, AdminPaymentListView, AdminPaymentRecheckView,
    AdminPaymentRefundedView, InitiatePaymentView, MonnifyWebhookView,
    PaymentConfigView, PaymentStatusView,
)

urlpatterns = [
    path('config/', PaymentConfigView.as_view(), name='payment-config'),
    path('orders/<int:order_id>/initiate/', InitiatePaymentView.as_view(), name='payment-initiate'),
    path('orders/<int:order_id>/status/', PaymentStatusView.as_view(), name='payment-status'),
    path('webhook/monnify/', MonnifyWebhookView.as_view(), name='payment-webhook-monnify'),
    path('admin/gateway-check/', AdminGatewayCheckView.as_view(), name='admin-gateway-check'),
    path('admin/', AdminPaymentListView.as_view(), name='admin-payments'),
    path('admin/<int:pk>/', AdminPaymentDetailView.as_view(), name='admin-payment-detail'),
    path('admin/<int:pk>/recheck/', AdminPaymentRecheckView.as_view(), name='admin-payment-recheck'),
    path('admin/<int:pk>/refunded/', AdminPaymentRefundedView.as_view(), name='admin-payment-refunded'),
]
