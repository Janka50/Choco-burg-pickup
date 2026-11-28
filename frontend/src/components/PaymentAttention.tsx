import React, { useCallback, useEffect, useState } from 'react';
import { IonButton, IonSpinner } from '@ionic/react';
import { AdminPayment, AdminPaymentSummary, GatewayCheck, paymentService } from '../services/payments';

const naira = (v: string | number | null | undefined) =>
  '₦' + (parseFloat(String(v ?? 0)) || 0).toLocaleString('en-NG', {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });

const ISSUE_LABEL: Record<string, string> = {
  UNDERPAID: 'Customer paid less than the order total',
  OVERPAID: 'Customer paid more than the order total',
  LATE_PAYMENT: 'Paid after the order was closed',
  DUPLICATE_PAYMENT: 'Order was already paid by another payment',
  REVERSED: 'Payment was reversed by the bank',
};

const box: React.CSSProperties = {
  background: 'white', borderRadius: 14, padding: 14,
  boxShadow: '0 2px 8px rgba(9,107,172,0.10)',
};

interface Props {
  /** Called after an action succeeded, so the page can refresh its own totals. */
  onChanged?: () => void;
}

const PaymentAttentionPanel: React.FC<Props> = ({ onChanged }) => {
  const [items, setItems] = useState<AdminPayment[]>([]);
  const [summary, setSummary] = useState<AdminPaymentSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [note, setNote] = useState('');

  const load = useCallback(async () => {
    try {
      const { data } = await paymentService.adminList({ attention: 1, limit: 20 });
      setItems(data.results);
      setSummary(data.summary);
      setError('');
    } catch {
      setError('Could not load payment problems.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const done = async () => {
    await load();
    if (onChanged) onChanged();
  };

  const recheck = async (p: AdminPayment) => {
    setBusyId(p.id);
    setNote('');
    try {
      const { data } = await paymentService.adminRecheck(p.id);
      setNote(`Checked ${p.order_reference}: payment is now ${data.payment.status}.`);
      await done();
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Could not check this payment.');
    } finally {
      setBusyId(null);
    }
  };

  const markRefunded = async (p: AdminPayment) => {
    const text = window.prompt(
      `Mark the ${naira(p.refund_amount)} refund for ${p.order_reference} as sent?\n\n` +
      'Add a short note (for example: refunded from the Monnify dashboard):',
      'Refunded from the Monnify dashboard',
    );
    if (text === null) return;
    setBusyId(p.id);
    setNote('');
    try {
      await paymentService.adminMarkRefunded(p.id, text);
      setNote(`Refund for ${p.order_reference} marked as sent.`);
      await done();
    } catch (e: any) {
      setError(e?.response?.data?.detail || 'Could not mark this refund.');
    } finally {
      setBusyId(null);
    }
  };

  if (loading) {
    return <div style={{ display: 'flex', justifyContent: 'center', padding: 12 }}><IonSpinner name="dots" /></div>;
  }

  if (items.length === 0) {
    return (
      <div style={{ ...box, marginBottom: 14, color: '#2D7A3A', fontSize: 13, fontWeight: 600 }}>
        ✅ No payment problems right now.
        {error && <span style={{ color: '#C0392B', marginLeft: 8 }}>{error}</span>}
      </div>
    );
  }

  return (
    <div style={{ ...box, marginBottom: 14, border: '2px solid #eeab34' }}>
      <div style={{ fontWeight: 700, color: '#096bac', marginBottom: 4 }}>
        ⚠️ Payments that need attention ({items.length})
      </div>
      {summary && summary.refunds_due > 0 && (
        <div style={{ fontSize: 13, color: '#4f6b80', marginBottom: 8 }}>
          {summary.refunds_due} refund(s) due, {naira(summary.refunds_due_total)} in total. Send each refund from
          your Monnify dashboard, then press <b>Mark refunded</b> here.
        </div>
      )}

      {note && <div style={{ background: '#EAF7EC', color: '#2D7A3A', padding: '6px 10px', borderRadius: 8, fontSize: 12, marginBottom: 8 }}>{note}</div>}
      {error && <div style={{ background: '#FDEDEC', color: '#C0392B', padding: '6px 10px', borderRadius: 8, fontSize: 12, marginBottom: 8 }}>{error}</div>}

      {items.map(p => (
        <div key={p.id} style={{ borderTop: '1px solid #cfe0ee', paddingTop: 10, marginTop: 10 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 700 }}>{p.order_reference}</div>
              <div style={{ fontSize: 12, color: '#4f6b80', wordBreak: 'break-all' }}>👤 {p.customer}</div>
            </div>
            <div style={{ textAlign: 'right', fontSize: 12, color: '#4f6b80' }}>
              <div>Order total {naira(p.order_total)}</div>
              <div>Received {naira(p.amount_received)}</div>
            </div>
          </div>

          <div style={{ fontSize: 13, marginTop: 6 }}>
            {ISSUE_LABEL[p.issue] || 'Needs a look'}
          </div>
          {p.refund_status === 'DUE' && (
            <div style={{ fontSize: 13, fontWeight: 600, color: '#B9770E', marginTop: 2 }}>
              💸 Refund due: {naira(p.refund_amount)}
              {p.refund_note ? <span style={{ fontWeight: 400 }}> — {p.refund_note}</span> : null}
            </div>
          )}

          <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
            {p.refund_status === 'DUE' && (
              <IonButton size="small" disabled={busyId === p.id} onClick={() => markRefunded(p)}>
                Mark refunded
              </IonButton>
            )}
            {p.gateway_reference && (p.issue === 'UNDERPAID' || p.issue === 'REVERSED' || p.status === 'INITIATED') && (
              <IonButton size="small" fill="outline" disabled={busyId === p.id} onClick={() => recheck(p)}>
                {busyId === p.id ? 'Checking…' : 'Re-check with Monnify'}
              </IonButton>
            )}
          </div>
        </div>
      ))}
    </div>
  );
};

// One line telling the admin whether the server can log in to the payment gateway
const GatewayStatus: React.FC = () => {
  const [info, setInfo] = useState<GatewayCheck | null>(null);

  useEffect(() => {
    paymentService.adminGatewayCheck()
      .then(({ data }) => setInfo(data))
      .catch(() => setInfo(null));
  }, []);

  if (!info) return null;
  return (
    <div style={{ fontSize: 12, marginBottom: 8, fontWeight: 600, color: info.ok ? '#2D7A3A' : '#C0392B' }}>
      🔌 Payment gateway: {info.ok ? 'connected' : 'NOT connected'} ({info.environment})
      {!info.ok && (
        <span style={{ fontWeight: 400 }}>
          {' '}— {info.detail} The server sees an API key starting "{info.api_key_prefix}" of length {info.api_key_length}
          {' '}and a secret key of length {info.secret_key_length}. Test keys should be 18 and 32.
        </span>
      )}
      {info.ok && !info.online_payments_enabled && (
        <span style={{ fontWeight: 400, color: '#4f6b80' }}> · online payment is switched off</span>
      )}
    </div>
  );
};

const PaymentAttention: React.FC<Props> = (props) => (
  <>
    <GatewayStatus />
    <PaymentAttentionPanel {...props} />
  </>
);

export default PaymentAttention;
