import React, { useEffect, useRef, useState } from 'react';
import {
  IonPage, IonContent, IonHeader, IonToolbar, IonTitle, IonSpinner, IonButton,
} from '@ionic/react';
import { useHistory, useLocation } from 'react-router-dom';
import { paymentService, PaymentStatus } from '../services/payments';

// Once the payment is in one of these states there is nothing left to wait for.
const SETTLED = [
  'PAID', 'REFUND_DUE', 'REFUNDED', 'NOT_REQUIRED',
  'PAYMENT_REVERSED', 'UNPAID', 'PAY_AT_PICKUP',
];
const FAST_MS = 3000;
const SLOW_MS = 8000;
const FAST_FOR_MS = 60 * 1000;
const GIVE_UP_MS = 10 * 60 * 1000;

const card: React.CSSProperties = {
  background: 'white', borderRadius: 18, padding: '28px 22px', textAlign: 'center',
  boxShadow: '0 2px 12px rgba(9,107,172,0.12)',
};

const PaymentReturnPage: React.FC = () => {
  const history = useHistory();
  const { search } = useLocation();
  const orderId = Number(new URLSearchParams(search).get('order'));

  const [status, setStatus] = useState<PaymentStatus | null>(null);
  const [error, setError] = useState('');
  const [gaveUp, setGaveUp] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const startedAt = useRef(Date.now());

  useEffect(() => {
    if (!orderId) return;
    let cancelled = false;
    let timer: number | undefined;

    const check = async () => {
      try {
        const { data } = await paymentService.status(orderId);
        if (cancelled) return;
        setStatus(data);
        setError('');
        if (SETTLED.includes(data.payment_status)) return;
      } catch (e: any) {
        if (cancelled) return;
        if (e?.response?.status === 404) {
          setError('We could not find this order.');
          return;
        }
        setError('Could not check the payment just now. Trying again…');
      }
      const elapsed = Date.now() - startedAt.current;
      if (elapsed > GIVE_UP_MS) {
        setGaveUp(true);
        return;
      }
      timer = window.setTimeout(check, elapsed < FAST_FOR_MS ? FAST_MS : SLOW_MS);
    };

    check();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [orderId]);

  const payAgain = async () => {
    setRetrying(true);
    try {
      const { data } = await paymentService.initiate(orderId);
      window.location.href = data.checkout_url;
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Could not start the payment. Please try again.');
      setRetrying(false);
    }
  };

  const goOrders = () => history.replace('/orders');

  const reference = status?.order_reference || (orderId ? `ORD-${String(orderId).padStart(6, '0')}` : '');
  const state = status?.payment_status;

  let icon = '⏳';
  let title = 'Confirming your payment…';
  let message = 'This usually takes a few seconds. Please keep this page open.';
  let showSpinner = true;
  let canPayAgain = false;

  if (!orderId) {
    icon = '❓'; title = 'Missing order'; showSpinner = false;
    message = 'We could not tell which order this is. Check My Orders for its status.';
  } else if (error === 'We could not find this order.') {
    icon = '❓'; title = 'Order not found'; showSpinner = false; message = error;
  } else if (state === 'PAID') {
    icon = '✅'; title = 'Payment received'; showSpinner = false;
    message = `Thank you! Order ${reference} is paid and waiting for approval. You can follow it in My Orders.`;
  } else if (state === 'REFUND_DUE') {
    icon = '💸'; title = 'Refund on the way'; showSpinner = false;
    message = `We received a payment for order ${reference}, but the order is no longer active. Your refund is being processed.`;
  } else if (state === 'REFUNDED') {
    icon = '💸'; title = 'Payment refunded'; showSpinner = false;
    message = `The payment for order ${reference} has been refunded.`;
  } else if (state === 'PAYMENT_REVERSED') {
    icon = '⚠️'; title = 'Payment reversed'; showSpinner = false;
    message = `The bank reversed the payment for order ${reference}. Please contact us so we can sort it out.`;
  } else if (state === 'NOT_REQUIRED') {
    icon = '🚫'; title = 'Order cancelled'; showSpinner = false;
    message = status?.order_status === 'CANCELLED'
      ? 'This order was cancelled because the payment was not completed in time. You can place it again from the shop.'
      : 'No payment is needed for this order.';
  } else if (state === 'UNPAID') {
    icon = '⚠️'; title = 'Payment not completed'; showSpinner = false; canPayAgain = true;
    message = `Order ${reference} is saved, but it has not been paid yet.`;
  } else if (state === 'PAY_AT_PICKUP') {
    icon = '🛍️'; title = 'Order saved'; showSpinner = false;
    message = `Order ${reference} is saved. You can pay when you pick it up.`;
  } else if (gaveUp) {
    icon = '⏳'; title = 'Still waiting for the bank'; showSpinner = false; canPayAgain = true;
    message = 'We have not received confirmation yet. If you already paid, it will show up in My Orders as soon as the bank confirms. You can also continue the payment.';
  }

  return (
    <IonPage>
      <IonHeader>
        <IonToolbar><IonTitle>Payment</IonTitle></IonToolbar>
      </IonHeader>
      <IonContent style={{ '--background': '#f4f8fb' } as React.CSSProperties}>
        <div style={{ padding: 20, maxWidth: 480, margin: '40px auto 0' }}>
          <div style={card}>
            <div style={{ fontSize: 56, marginBottom: 6 }}>{icon}</div>
            <h2 style={{ margin: '0 0 8px', color: '#096bac' }}>{title}</h2>
            <p style={{ margin: '0 0 18px', color: '#4f6b80', fontSize: 14, lineHeight: 1.5 }}>{message}</p>

            {showSpinner && (
              <div style={{ display: 'flex', justifyContent: 'center', marginBottom: 16 }}>
                <IonSpinner name="crescent" />
              </div>
            )}

            {error && error !== 'We could not find this order.' && (
              <p style={{ color: '#C0392B', fontSize: 13, margin: '0 0 12px' }}>{error}</p>
            )}

            {canPayAgain && (
              <IonButton expand="block" disabled={retrying} onClick={payAgain}>
                {retrying ? 'Opening payment…' : 'Continue payment'}
              </IonButton>
            )}
            <IonButton expand="block" fill={canPayAgain ? 'outline' : 'solid'} onClick={goOrders}>
              View my orders
            </IonButton>
          </div>
        </div>
      </IonContent>
    </IonPage>
  );
};

export default PaymentReturnPage;
