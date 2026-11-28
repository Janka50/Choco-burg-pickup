import { api } from './api';

export type PaymentState =
  | 'PAY_AT_PICKUP' | 'AWAITING_PAYMENT' | 'PAID' | 'UNPAID'
  | 'REFUND_DUE' | 'REFUNDED' | 'PAYMENT_REVERSED' | 'NOT_REQUIRED';

export interface CustomerPayment {
  id: number;
  reference: string;
  status: string;
  amount_expected: string;
  amount_received: string;
  refund_status: string;
  refund_amount: string;
  checkout_url: string;
  expires_at: string;
  paid_at: string | null;
  created_at: string;
}

export interface PaymentStatus {
  order_id: number;
  order_reference: string;
  order_status: string;
  payment_method: string;
  payment_status: PaymentState;
  paid: boolean;
  payment: CustomerPayment | null;
}

export interface AdminPayment {
  id: number;
  order: number;
  order_reference: string;
  order_status: string;
  order_total: string;
  customer: string;
  reference: string;
  gateway_reference: string | null;
  status: string;
  issue: string;
  amount_expected: string;
  amount_received: string;
  method_used: string;
  refund_status: string;
  refund_amount: string;
  refund_note: string;
  refunded_at: string | null;
  expires_at: string;
  paid_at: string | null;
  last_verified_at: string | null;
  created_at: string;
}

export interface AdminPaymentSummary {
  refunds_due: number;
  refunds_due_total: string;
  underpaid: number;
  reversed: number;
}

export interface GatewayCheck {
  ok: boolean;
  detail: string;
  environment: 'sandbox' | 'live';
  online_payments_enabled: boolean;
  api_key_prefix: string;
  api_key_length: number;
  secret_key_length: number;
  contract_code_set: boolean;
  redirect_url: string;
}

export const paymentService = {
  // Customer
  config: () =>
    api.get<{ online_payments_enabled: boolean; expiry_minutes: number }>('/payments/config/'),
  initiate: (orderId: number) =>
    api.post<CustomerPayment>(`/payments/orders/${orderId}/initiate/`),
  status: (orderId: number) =>
    api.get<PaymentStatus>(`/payments/orders/${orderId}/status/`),

  // Admin
  adminList: (params: Record<string, string | number>) =>
    api.get<{
      count: number; limit: number; offset: number;
      summary: AdminPaymentSummary; results: AdminPayment[];
    }>('/payments/admin/', { params }),
  adminGatewayCheck: () =>
    api.get<GatewayCheck>('/payments/admin/gateway-check/'),
  adminRecheck: (id: number) =>
    api.post<{ outcome: string; payment: AdminPayment }>(`/payments/admin/${id}/recheck/`),
  adminMarkRefunded: (id: number, note: string) =>
    api.post<AdminPayment>(`/payments/admin/${id}/refunded/`, { note }),
};
