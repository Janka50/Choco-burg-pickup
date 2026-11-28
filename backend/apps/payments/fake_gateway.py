"""A stand-in gateway for automated tests. Never used in production."""
from decimal import Decimal

from .gateway import GatewayError, InitResult, VerifyResult, WebhookMixin, to_money


class FakeGateway(WebhookMixin):
    name = 'fake'

    def __init__(self, secret_key='test-secret'):
        self.secret_key = secret_key
        self.transactions = {}
        self.initialize_calls = []
        self.verify_calls = []
        self.verify_down = False     # simulate the gateway being unreachable
        self.initialize_down = False
        self.credentials_ok = True   # simulate wrong keys
        self._n = 0

    def check_credentials(self):
        if not self.credentials_ok:
            raise GatewayError("Payment gateway login failed.")
        return True

    def initialize(self, *, reference, amount, customer_name, customer_email,
                   description, redirect_url, methods=('CARD', 'ACCOUNT_TRANSFER')):
        if self.initialize_down:
            raise GatewayError("Could not reach the payment gateway.")
        self._n += 1
        gw_ref = f"FAKE|{self._n:06d}"
        amount = to_money(amount)
        self.transactions[gw_ref] = {
            'payment_reference': reference, 'status': 'PENDING',
            'amount_paid': Decimal('0.00'), 'amount_payable': amount, 'method': '',
        }
        self.initialize_calls.append({'reference': reference, 'amount': amount,
                                      'redirect_url': redirect_url, 'email': customer_email})
        return InitResult(gw_ref, reference, f"https://fake.checkout/{self._n}")

    def set_status(self, gateway_reference, status, amount_paid=None, method='ACCOUNT_TRANSFER'):
        t = self.transactions[gateway_reference]
        t['status'] = status
        if amount_paid is not None:
            t['amount_paid'] = to_money(amount_paid)
        t['method'] = method

    def verify(self, gateway_reference):
        self.verify_calls.append(gateway_reference)
        if self.verify_down:
            raise GatewayError("Could not reach the payment gateway.")
        t = self.transactions.get(gateway_reference)
        if t is None:
            raise GatewayError("Unknown transaction.")
        return VerifyResult(gateway_reference, t['payment_reference'], t['status'],
                            t['amount_paid'], t['amount_payable'], t['method'], dict(t))

    def webhook(self, gateway_reference, event_type='SUCCESSFUL_TRANSACTION'):
        """Build (raw_body, signature) as Monnify would send them for this transaction."""
        import json
        t = self.transactions[gateway_reference]
        body = {'eventType': event_type, 'eventData': {
            'transactionReference': gateway_reference,
            'paymentReference': t['payment_reference'],
            'amountPaid': str(t['amount_paid']),
            'totalPayable': str(t['amount_payable']),
            'paymentStatus': t['status'],
            'paymentMethod': t['method'],
        }}
        raw = json.dumps(body).encode('utf-8')
        return raw, self.sign(raw)
