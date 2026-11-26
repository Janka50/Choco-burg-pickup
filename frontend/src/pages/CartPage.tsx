import React, { useEffect, useState } from 'react';
import {
  IonPage, IonContent, IonHeader, IonToolbar, IonTitle,
  IonButton, IonSpinner,
} from '@ionic/react';
import { useCart } from '../context/CartContext';
import { orderService } from '../services/api';
import { paymentService } from '../services/payments';
import { useHistory } from 'react-router-dom';

const CartPage: React.FC = () => {
  const { items, removeItem, updateQuantity, clearCart, totalPrice } = useCart();
  const [loading, setLoading] = useState(false);
  const [notes, setNotes] = useState('');
  const [error, setError] = useState('');
  const history = useHistory();
  const [method, setMethod] = useState<'ONLINE' | 'PAY_AT_PICKUP'>('PAY_AT_PICKUP');
  const [onlineEnabled, setOnlineEnabled] = useState(false);

  // Offer online payment only when the server says it is switched on
  useEffect(() => {
    paymentService.config()
      .then(({ data }) => {
        setOnlineEnabled(!!data.online_payments_enabled);
        if (data.online_payments_enabled) setMethod('ONLINE');
      })
      .catch(() => setOnlineEnabled(false));
  }, []);

  const handleCheckout = async () => {
    if (!window.confirm(`Place order for ₦${totalPrice.toLocaleString()}?`)) return;
    setLoading(true);
    setError('');
    try {
      const orderItems = items.map(i => ({ product_id: i.product.id, quantity: i.quantity }));
      const { data: order } = await orderService.create(orderItems, notes || undefined);
      clearCart();
      if (method === 'ONLINE' && onlineEnabled) {
        try {
          const { data: payment } = await paymentService.initiate(order.id);
          window.location.href = payment.checkout_url; // leave for the secure payment page
          return;
        } catch {
          // The order is saved; the customer can retry from My Orders.
        }
      }
      history.replace('/orders');
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Order failed. Try again.');
    } finally {
      setLoading(false);
    }
  };

  if (items.length === 0) {
    return (
      <IonPage>
        <IonHeader>
          <IonToolbar><IonTitle>My Cart</IonTitle></IonToolbar>
        </IonHeader>
        <IonContent>
          <div style={{ textAlign: 'center', padding: '60px 20px', color: '#4f6b80' }}>
            <div style={{ fontSize: 64 }}>🛒</div>
            <h2 style={{ fontFamily: 'serif' }}>Your cart is empty</h2>
            <p>Add some chocolates from the shop!</p>
            <IonButton routerLink="/shop">Browse Menu</IonButton>
          </div>
        </IonContent>
      </IonPage>
    );
  }

  return (
    <IonPage>
      <IonHeader>
        <IonToolbar>
          <IonTitle>My Cart ({items.length} items)</IonTitle>
        </IonToolbar>
      </IonHeader>
      <IonContent>
        <div style={{ padding: 16, maxWidth: 600, margin: '0 auto' }}>
          {error && (
            <div style={{ background: '#FDEDEC', color: '#C0392B', padding: '10px 14px', borderRadius: 8, marginBottom: 16 }}>
              {error}
            </div>
          )}

          {items.map(item => (
            <div key={item.product.id} style={{ display: 'flex', alignItems: 'center', background: 'white', borderRadius: 14, padding: 14, marginBottom: 12, gap: 12, boxShadow: '0 2px 8px rgba(0,0,0,0.07)' }}>
              <div style={{ width: 52, height: 52, borderRadius: 10, background: '#e3eef6', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 28, flexShrink: 0 }}>
                🍫
              </div>
              <div style={{ flex: 1 }}>
                <p style={{ fontWeight: 600, margin: '0 0 4px', fontSize: 15 }}>{item.product.name}</p>
                <p style={{ margin: 0, fontSize: 13, color: '#4f6b80' }}>₦{(parseFloat(item.product.price) * item.quantity).toLocaleString()}</p>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <button onClick={() => updateQuantity(item.product.id, item.quantity - 1)}
                  style={{ width: 32, height: 32, borderRadius: '50%', border: '2px solid #2b86bf', background: 'transparent', color: '#2b86bf', fontSize: 18, cursor: 'pointer' }}>
                  -
                </button>
                <span style={{ fontWeight: 700, minWidth: 20, textAlign: 'center' }}>{item.quantity}</span>
                <button onClick={() => updateQuantity(item.product.id, item.quantity + 1)}
                  disabled={item.quantity >= item.product.stock_quantity}
                  style={{ width: 32, height: 32, borderRadius: '50%', border: 'none', background: '#2b86bf', color: 'white', fontSize: 18, cursor: 'pointer' }}>
                  +
                </button>
                <button onClick={() => removeItem(item.product.id)}
                  style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 18, color: '#C0392B', padding: 4 }}>
                  🗑
                </button>
              </div>
            </div>
          ))}

          <div style={{ marginTop: 16 }}>
            <label style={{ fontSize: 13, fontWeight: 600, color: '#4f6b80', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
              Notes (optional)
            </label>
            <textarea
              value={notes}
              onChange={e => setNotes(e.target.value)}
              rows={3}
              placeholder="Any special requests..."
              style={{ width: '100%', borderRadius: 10, border: '2px solid #cfe0ee', padding: '10px 12px', fontFamily: 'inherit', fontSize: 14, marginTop: 6, resize: 'none', outline: 'none' }}
            />
          </div>

          {onlineEnabled && (
            <div style={{ marginTop: 16 }}>
              <label style={{ fontSize: 13, fontWeight: 600, color: '#4f6b80', textTransform: 'uppercase', letterSpacing: '0.5px' }}>
                How would you like to pay?
              </label>
              <div style={{ display: 'flex', gap: 10, marginTop: 6 }}>
                {([
                  ['ONLINE', '💳 Pay online now', 'Card or bank transfer'],
                  ['PAY_AT_PICKUP', '🛍️ Pay at pickup', 'Pay when you collect'],
                ] as const).map(([value, title, hint]) => (
                  <button key={value} type="button" onClick={() => setMethod(value)}
                    style={{
                      flex: 1, textAlign: 'left', cursor: 'pointer', borderRadius: 12, padding: '10px 12px',
                      background: method === value ? '#e3eef6' : 'white',
                      border: method === value ? '2px solid #096bac' : '2px solid #cfe0ee',
                    }}>
                    <div style={{ fontWeight: 700, fontSize: 14, color: '#096bac' }}>{title}</div>
                    <div style={{ fontSize: 12, color: '#4f6b80', marginTop: 2 }}>{hint}</div>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div style={{ background: 'white', borderRadius: 16, padding: 20, marginTop: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700, fontSize: 18, color: '#043553', borderTop: '2px solid #cfe0ee', paddingTop: 12 }}>
              <span>Total</span>
              <span>₦{totalPrice.toLocaleString()}</span>
            </div>
          </div>

          <button
            onClick={handleCheckout}
            disabled={loading}
            style={{ width: '100%', background: '#096bac', color: '#ffffff', border: 'none', borderRadius: 12, padding: '14px 24px', fontSize: 15, fontWeight: 600, cursor: 'pointer', marginTop: 16 }}>
            {loading ? 'Placing Order...' : (onlineEnabled && method === 'ONLINE' ? `Pay Now • ₦${totalPrice.toLocaleString()}` : `Place Order • ₦${totalPrice.toLocaleString()}`)}
          </button>
        </div>
      </IonContent>
    </IonPage>
  );
};

export default CartPage;
