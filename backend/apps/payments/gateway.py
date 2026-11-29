"""
Monnify gateway client. Kept free of Django imports (apart from get_gateway)
so it can be unit-tested on its own and swapped for another gateway later.

Facts this code relies on (from Monnify's documentation):
  - Initialize: POST /api/v1/merchant/transactions/init-transaction  -> checkoutUrl,
    transactionReference
  - Verify:     GET  /api/v2/transactions/{url-encoded transactionReference}
    -> paymentStatus (PAID, OVERPAID, PARTIALLY_PAID, PENDING, ABANDONED,
    CANCELLED, FAILED, REVERSED, EXPIRED), amountPaid, totalPayable
  - Webhook:   header `monnify-signature` = HMAC-SHA512(client secret, raw body), hex
The login call (Basic auth -> accessToken) is confirmed in the sandbox in step 8.
"""
import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

TWO_PLACES = Decimal('0.01')


class GatewayError(Exception):
    """Anything that goes wrong talking to the gateway. Never leaks secrets."""


@dataclass(frozen=True)
class InitResult:
    gateway_reference: str
    payment_reference: str
    checkout_url: str


@dataclass(frozen=True)
class VerifyResult:
    gateway_reference: str
    payment_reference: str
    status: str            # Monnify's paymentStatus, upper-case
    amount_paid: Decimal
    amount_payable: Decimal
    method: str
    raw: dict


def to_money(value, field='amount'):
    try:
        return Decimal(str(value)).quantize(TWO_PLACES)
    except (InvalidOperation, ValueError, TypeError):
        raise GatewayError(f"Gateway sent an invalid {field}.")


def default_http(method, url, headers, body, timeout):
    """Returns (http_status, parsed_json_or_None). Raises GatewayError on network failure."""
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'User-Agent': 'Chocoburg-Server/1.0', 'Accept': 'application/json', **headers}
    req = urlrequest.Request(url, data=data, method=method, headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urlerror.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urlerror.URLError, TimeoutError, OSError):
        raise GatewayError("Could not reach the payment gateway.")
    try:
        return status, json.loads(raw.decode('utf-8')) if raw else None
    except ValueError:
        return status, None


class WebhookMixin:
    secret_key = ''

    def sign(self, raw_body: bytes) -> str:
        return hmac.new(self.secret_key.encode(), raw_body, hashlib.sha512).hexdigest()

    def verify_signature(self, raw_body: bytes, signature) -> bool:
        if not signature or not self.secret_key:
            return False
        expected = self.sign(raw_body)
        return hmac.compare_digest(expected, str(signature).strip().lower())

    def parse_webhook(self, raw_body: bytes) -> dict:
        try:
            payload = json.loads(raw_body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise GatewayError("Webhook body is not valid JSON.")
        if (not isinstance(payload, dict) or not payload.get('eventType')
                or not isinstance(payload.get('eventData'), dict)):
            raise GatewayError("Webhook body has an unexpected shape.")
        return payload


class MonnifyGateway(WebhookMixin):
    name = 'monnify'

    def __init__(self, base_url, api_key, secret_key, contract_code,
                 http=default_http, timeout=20, clock=time.time):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.secret_key = secret_key
        self.contract_code = contract_code
        self._http = http
        self._timeout = timeout
        self._clock = clock
        self._token = None
        self._token_expires_at = 0.0

    # ── auth ────────────────────────────────────────────────────────────────
    def _login(self):
        basic = base64.b64encode(f"{self.api_key}:{self.secret_key}".encode()).decode()
        status, data = self._http(
            'POST', f"{self.base_url}/api/v1/auth/login",
            {'Authorization': f"Basic {basic}", 'Content-Type': 'application/json'},
            None, self._timeout,
        )
        payload = data if isinstance(data, dict) else {}
        body = payload.get('responseBody') or {}
        if status != 200 or not payload.get('requestSuccessful') or not body.get('accessToken'):
            reason = str(payload.get('responseMessage') or 'no details from the gateway').rstrip('.')
            raise GatewayError(f"Payment gateway login failed (HTTP {status}): {reason}.")
        self._token = body['accessToken']
        self._token_expires_at = self._clock() + int(body.get('expiresIn') or 300)

    def _bearer(self, force=False):
        if force or not self._token or self._clock() >= self._token_expires_at - 60:
            self._login()
        return self._token

    def check_credentials(self):
        """Log in to the gateway. Raises GatewayError if the keys are not accepted."""
        self._login()
        return True

    def _call(self, method, path, body=None):
        for attempt in (1, 2):
            status, data = self._http(
                method, f"{self.base_url}{path}",
                {'Authorization': f"Bearer {self._bearer(force=(attempt == 2))}",
                 'Content-Type': 'application/json'},
                body, self._timeout,
            )
            if status == 401 and attempt == 1:
                continue  # token expired early: log in again and retry once
            break
        if status < 200 or status >= 300 or not isinstance(data, dict) or not data.get('requestSuccessful'):
            message = data.get('responseMessage') if isinstance(data, dict) else ''
            raise GatewayError(f"Payment gateway error ({status}): {message or 'no details'}")
        return data.get('responseBody') or {}

    # ── operations ──────────────────────────────────────────────────────────
    def initialize(self, *, reference, amount, customer_name, customer_email,
                   description, redirect_url, methods=('CARD', 'ACCOUNT_TRANSFER')):
        amount = to_money(amount)
        result = self._call('POST', '/api/v1/merchant/transactions/init-transaction', {
            'amount': float(amount),
            'customerName': customer_name,
            'customerEmail': customer_email,
            'paymentReference': reference,
            'paymentDescription': description,
            'currencyCode': 'NGN',
            'contractCode': self.contract_code,
            'redirectUrl': redirect_url,
            'paymentMethods': list(methods),
        })
        gw_ref, url = result.get('transactionReference'), result.get('checkoutUrl')
        if not gw_ref or not url:
            raise GatewayError("Payment gateway did not return a checkout link.")
        return InitResult(gw_ref, result.get('paymentReference') or reference, url)

    def verify(self, gateway_reference):
        if not gateway_reference:
            raise GatewayError("Missing transaction reference.")
        quoted = urlparse.quote(gateway_reference, safe='')
        r = self._call('GET', f"/api/v2/transactions/{quoted}")
        return VerifyResult(
            gateway_reference=r.get('transactionReference') or gateway_reference,
            payment_reference=r.get('paymentReference') or '',
            status=str(r.get('paymentStatus') or '').upper(),
            amount_paid=to_money(r.get('amountPaid', 0), 'amountPaid'),
            amount_payable=to_money(r.get('totalPayable', 0), 'totalPayable'),
            method=str(r.get('paymentMethod') or ''),
            raw=r,
        )


_cached = {'key': None, 'gateway': None}
_override = None


def set_gateway(gateway):
    """Tests use this to plug in a fake gateway. Pass None to go back to the real one."""
    global _override
    _override = gateway


def get_gateway():
    if _override is not None:
        return _override
    from django.conf import settings
    wanted = ('MONNIFY_BASE_URL', 'MONNIFY_API_KEY', 'MONNIFY_SECRET_KEY', 'MONNIFY_CONTRACT_CODE')
    missing = [n for n in wanted if not getattr(settings, n, '')]
    if missing:
        raise GatewayError("Payment gateway is not configured (missing: " + ', '.join(missing) + ").")
    key = tuple(getattr(settings, n) for n in wanted)
    if _cached['key'] != key:  # reuse one instance so the login token is cached
        _cached['key'] = key
        _cached['gateway'] = MonnifyGateway(*key)
    return _cached['gateway']
