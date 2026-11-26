import React, { useState, useEffect, useRef } from 'react';
import {
  IonPage, IonContent, IonHeader, IonToolbar, IonTitle,
  IonSpinner, IonRefresher, IonRefresherContent, IonButton,
} from '@ionic/react';
import { orderService } from '../services/api';
import { paymentService } from '../services/payments';
import { Order, OrderStatus } from '../types';

const STATUS_COLOR: Record<OrderStatus, string> = {
  PENDING: '#E67E22',
  APPROVED: '#2D7A3A',
  REJECTED: '#C0392B',
  COMPLETED: '#1A5DB5',
  CANCELLED: '#666',
};

const STATUS_BG: Record<OrderStatus, string> = {
  PENDING: '#FEF9E7',
  APPROVED: '#EAF7EC',
  REJECTED: '#FDEDEC',
  COMPLETED: '#EAF2FF',
  CANCELLED: '#F5F5F5',
};

const STATUS_ICON: Record<OrderStatus, string> = {
  PENDING: '⏳',
  APPROVED: '✅',
  REJECTED: '❌',
  COMPLETED: '🎉',
  CANCELLED: '🚫',
};

const PAYMENT_LABEL: Record<string, string> = {
  PAY_AT_PICKUP: 'Pay at pickup',
  AWAITING_PAYMENT: 'Awaiting payment',
  PAID: 'Paid',
  UNPAID: 'Not paid yet',
  REFUND_DUE: 'Refund on the way',
  REFUNDED: 'Refunded',
  PAYMENT_REVERSED: 'Payment reversed',
  NOT_REQUIRED: 'No payment due',
};

const paymentLabel = (order: Order) =>
  PAYMENT_LABEL[order.payment_status ?? ''] ?? 'Pay at pickup';

const OrderHistoryPage: React.FC = () => {
  const [orders, setOrders] = useState<Order[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const pollRef = useRef<number | null>(null);
  const [onlineEnabled, setOnlineEnabled] = useState(false);
  const [payingId, setPayingId] = useState<number | null>(null);

  const fetchOrders = async () => {
    try {
      const { data } = await orderService.list();
      setOrders(data.results || data);
      setError('');
    } catch {
      setError('Failed to load orders.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchOrders();
    paymentService.config()
      .then(({ data }) => setOnlineEnabled(!!data.online_payments_enabled))
      .catch(() => setOnlineEnabled(false));
    pollRef.current = window.setInterval(fetchOrders, 20000);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  const handlePay = async (order: Order) => {
    setPayingId(order.id);
    setError('');
    try {
      const { data } = await paymentService.initiate(order.id);
      window.location.href = data.checkout_url; // leave for the secure payment page
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Could not start the payment. Please try again.');
      setPayingId(null);
    }
  };

  const handleRefresh = async (event: CustomEvent) => {
    await fetchOrders();
    (event.target as HTMLIonRefresherElement).complete();
  };

  return (
    <IonPage>
      <IonHeader>
        <IonToolbar><IonTitle>My Orders</IonTitle></IonToolbar>
      </IonHeader>
      <IonContent>
        <IonRefresher slot="fixed" onIonRefresh={handleRefresh}>
          <IonRefresherContent />
        </IonRefresher>

        <div style={{ padding: 16, maxWidth: 600, margin: '0 auto' }}>
          {loading && (
            <div style={{ display: 'flex', justifyContent: 'center', padding: 40 }}>
              <IonSpinner name="crescent" />
            </div>
          )}

          {error && (
            <div style={{ color: '#C0392B', background: '#FDEDEC', padding: '10px 14px', borderRadius: 8 }}>
              {error}
            </div>
          )}

          {!loading && orders.length === 0 && (
            <div style={{ textAlign: 'center', padding: '60px 20px', color: '#4f6b80' }}>
              <div style={{ fontSize: 56 }}>📦</div>
              <h3 style={{ fontFamily: 'serif' }}>No orders yet</h3>
              <p>Place your first order!</p>
              <IonButton routerLink="/shop">Browse Menu</IonButton>
            </div>
          )}

          {orders.map(order => (
            <div key={order.id} style={{ background: 'white', borderRadius: 16, padding: 16, marginBottom: 14, boxShadow: '0 2px 8px rgba(0,0,0,0.07)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 10 }}>
                <div>
                  <h3 style={{ fontFamily: 'serif', margin: '0 0 4px', fontSize: 17 }}>Order ORD-{String(order.id).padStart(6, '0')}</h3>
                  <p style={{ margin: 0, fontSize: 12, color: '#4f6b80' }}>
                    {new Date(order.created_at).toLocaleDateString('en-NG', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })}
                  </p>
                </div>
                <span style={{ background: STATUS_BG[order.status], color: STATUS_COLOR[order.status], padding: '4px 10px', borderRadius: 20, fontSize: 12, fontWeight: 600 }}>
                  {STATUS_ICON[order.status]} {order.status}
                </span>
              </div>

              <div style={{ borderTop: '1px solid #cfe0ee', borderBottom: '1px solid #cfe0ee', padding: '8px 0', marginBottom: 10 }}>
                {order.items.map(item => (
                  <div key={item.id} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, marginBottom: 4 }}>
                    <span>{item.product_name} x{item.quantity}</span>
                    <span style={{ color: '#4f6b80' }}>₦{parseFloat(item.subtotal).toLocaleString()}</span>
                  </div>
                ))}
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                <span style={{ color: '#4f6b80', fontSize: 13 }}>{order.items.length} item{order.items.length !== 1 ? 's' : ''} · {paymentLabel(order)}</span>
                <span style={{ color: '#2b86bf', fontSize: 16 }}>₦{parseFloat(order.total_price).toLocaleString()}</span>
              </div>

              {onlineEnabled && order.status === 'PENDING'
                && ['PAY_AT_PICKUP', 'UNPAID', 'AWAITING_PAYMENT'].includes(order.payment_status ?? '') && (
                <IonButton expand="block" style={{ marginTop: 10 }}
                  disabled={payingId === order.id} onClick={() => handlePay(order)}>
                  {payingId === order.id
                    ? 'Opening payment…'
                    : order.payment_status === 'AWAITING_PAYMENT' ? 'Continue payment' : 'Pay online now'}
                </IonButton>
              )}

              {order.payment_status === 'REFUND_DUE' && (
                <div style={{ marginTop: 10, background: '#FEF9E7', color: '#B9770E', borderRadius: 8, padding: '8px 12px', fontSize: 13, fontWeight: 600 }}>
                  💸 We received your payment, but this order is closed. Your refund is being processed.
                </div>
              )}
              {order.payment_status === 'PAYMENT_REVERSED' && (
                <div style={{ marginTop: 10, background: '#FDEDEC', color: '#C0392B', borderRadius: 8, padding: '8px 12px', fontSize: 13, fontWeight: 600 }}>
                  ⚠️ The bank reversed this payment. Please contact us.
                </div>
              )}

              {order.status === 'APPROVED' && (
                <div style={{ marginTop: 10, background: '#EAF7EC', color: '#2D7A3A', borderRadius: 8, padding: '8px 12px', fontSize: 13, fontWeight: 600 }}>
                  🎉 Your order is ready! Come pick it up.
                </div>
              )}
            </div>
          ))}
        </div>
      </IonContent>
    </IonPage>
  );
};

export default OrderHistoryPage;
