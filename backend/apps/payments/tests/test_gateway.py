import hashlib
import hmac
import json
import unittest
from decimal import Decimal

from apps.payments.fake_gateway import FakeGateway
from apps.payments.gateway import GatewayError, MonnifyGateway, default_http


class FakeHttp:
    """Plays back queued (status, json) answers and records every call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({'method': method, 'url': url, 'headers': headers, 'body': body})
        if not self.answers:
            raise AssertionError(f"Unexpected extra HTTP call: {method} {url}")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


LOGIN_OK = (200, {'requestSuccessful': True, 'responseBody': {'accessToken': 'tok-1', 'expiresIn': 3000}})


def ok(body):
    return (200, {'requestSuccessful': True, 'responseMessage': 'success', 'responseBody': body})


def make(http, clock=None):
    kwargs = {'clock': clock} if clock else {}
    return MonnifyGateway('https://sandbox.monnify.com/', 'MK_TEST_X', 'SECRET', 'CONTRACT1', http=http, **kwargs)


class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.gw = make(FakeHttp())
        self.body = b'{"eventType":"SUCCESSFUL_TRANSACTION","eventData":{"paymentStatus":"PAID"}}'
        self.good = hmac.new(b'SECRET', self.body, hashlib.sha512).hexdigest()

    def test_valid_signature_accepted(self):
        self.assertTrue(self.gw.verify_signature(self.body, self.good))

    def test_uppercase_hex_accepted(self):
        self.assertTrue(self.gw.verify_signature(self.body, self.good.upper()))

    def test_tampered_body_rejected(self):
        self.assertFalse(self.gw.verify_signature(self.body.replace(b'PAID', b'PAYD'), self.good))

    def test_wrong_secret_rejected(self):
        other = hmac.new(b'OTHER', self.body, hashlib.sha512).hexdigest()
        self.assertFalse(self.gw.verify_signature(self.body, other))

    def test_missing_or_empty_signature_rejected(self):
        self.assertFalse(self.gw.verify_signature(self.body, None))
        self.assertFalse(self.gw.verify_signature(self.body, ''))

    def test_no_secret_configured_rejects_everything(self):
        gw = MonnifyGateway('https://x', 'k', '', 'c', http=FakeHttp())
        self.assertFalse(gw.verify_signature(self.body, hmac.new(b'', self.body, hashlib.sha512).hexdigest()))


class ParseWebhookTests(unittest.TestCase):
    def setUp(self):
        self.gw = make(FakeHttp())

    def test_valid(self):
        p = self.gw.parse_webhook(b'{"eventType":"SUCCESSFUL_TRANSACTION","eventData":{"a":1}}')
        self.assertEqual(p['eventType'], 'SUCCESSFUL_TRANSACTION')

    def test_rejects_garbage(self):
        for bad in (b'not json', b'', b'[]', b'{"eventType":"X"}', b'{"eventData":{}}',
                    b'{"eventType":"X","eventData":"nope"}', b'\xff\xfe'):
            with self.assertRaises(GatewayError, msg=bad):
                self.gw.parse_webhook(bad)


class AuthTests(unittest.TestCase):
    def test_login_uses_basic_auth_and_token_is_reused(self):
        http = FakeHttp(LOGIN_OK, ok({'transactionReference': 'A'}), ok({'transactionReference': 'B'}))
        gw = make(http)
        gw.verify('A')
        gw.verify('B')
        logins = [c for c in http.calls if c['url'].endswith('/api/v1/auth/login')]
        self.assertEqual(len(logins), 1)
        self.assertTrue(logins[0]['headers']['Authorization'].startswith('Basic '))
        self.assertEqual(http.calls[1]['headers']['Authorization'], 'Bearer tok-1')

    def test_expired_token_is_refreshed(self):
        now = [1000.0]
        http = FakeHttp(LOGIN_OK, ok({}), LOGIN_OK, ok({}))
        gw = make(http, clock=lambda: now[0])
        gw.verify('A')
        now[0] += 5000  # well past expiry
        gw.verify('A')
        self.assertEqual(len([c for c in http.calls if c['url'].endswith('/auth/login')]), 2)

    def test_401_triggers_one_relogin_and_retry(self):
        http = FakeHttp(LOGIN_OK, (401, {'requestSuccessful': False}), LOGIN_OK, ok({'transactionReference': 'A'}))
        r = make(http).verify('A')
        self.assertEqual(r.gateway_reference, 'A')

    def test_login_failure_raises(self):
        for answer in ((401, {'requestSuccessful': False}), (200, {'requestSuccessful': True, 'responseBody': {}}),
                       (500, None)):
            with self.assertRaises(GatewayError):
                make(FakeHttp(answer)).verify('A')


class LoginFailureReportingTests(unittest.TestCase):
    def test_says_what_the_gateway_answered(self):
        refused = (401, {'requestSuccessful': False, 'responseMessage': 'Invalid authentication credentials.'})
        with self.assertRaises(GatewayError) as ctx:
            make(FakeHttp(refused)).check_credentials()
        self.assertIn('401', str(ctx.exception))
        self.assertIn('Invalid authentication credentials', str(ctx.exception))

    def test_reports_a_non_json_refusal_by_status(self):
        with self.assertRaises(GatewayError) as ctx:
            make(FakeHttp((403, None))).check_credentials()
        self.assertIn('403', str(ctx.exception))

    def test_secrets_never_appear_in_the_message(self):
        with self.assertRaises(GatewayError) as ctx:
            make(FakeHttp((401, {'requestSuccessful': False, 'responseMessage': 'nope'}))).check_credentials()
        for secret in ('SECRET', 'MK_TEST_X'):
            self.assertNotIn(secret, str(ctx.exception))

    def test_good_credentials_pass(self):
        self.assertTrue(make(FakeHttp(LOGIN_OK)).check_credentials())


class RequestIdentityTests(unittest.TestCase):
    def test_requests_identify_themselves_and_keep_our_headers(self):
        from unittest import mock
        seen = {}

        class Resp:
            status = 200
            def read(self):
                return b'{}'
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        def fake_urlopen(req, timeout=None):
            seen['headers'] = {k.lower(): v for k, v in req.header_items()}
            return Resp()

        with mock.patch('apps.payments.gateway.urlrequest.urlopen', fake_urlopen):
            default_http('POST', 'https://example.test/x', {'Authorization': 'Basic abc'}, None, 5)
        self.assertIn('chocoburg', seen['headers']['user-agent'].lower())
        self.assertEqual(seen['headers']['authorization'], 'Basic abc')
        self.assertEqual(seen['headers']['accept'], 'application/json')


class InitializeTests(unittest.TestCase):
    def call(self, http):
        return make(http).initialize(
            reference='CB-1-ABC', amount=Decimal('1500.00'), customer_name='Ada',
            customer_email='ada@example.com', description='Order 1', redirect_url='https://app/return')

    def test_request_shape_and_result(self):
        http = FakeHttp(LOGIN_OK, ok({'transactionReference': 'MNFY|1', 'paymentReference': 'CB-1-ABC',
                                      'checkoutUrl': 'https://pay/checkout'}))
        res = self.call(http)
        sent = http.calls[1]
        self.assertEqual(sent['url'], 'https://sandbox.monnify.com/api/v1/merchant/transactions/init-transaction')
        self.assertEqual(sent['body']['amount'], 1500.0)
        self.assertEqual(sent['body']['paymentReference'], 'CB-1-ABC')
        self.assertEqual(sent['body']['contractCode'], 'CONTRACT1')
        self.assertEqual(sent['body']['currencyCode'], 'NGN')
        self.assertEqual(sent['body']['redirectUrl'], 'https://app/return')
        self.assertEqual((res.gateway_reference, res.checkout_url), ('MNFY|1', 'https://pay/checkout'))

    def test_failures_raise(self):
        cases = [
            (200, {'requestSuccessful': False, 'responseMessage': 'Bad contract'}),
            (500, {'requestSuccessful': False}),
            (200, {'requestSuccessful': True, 'responseBody': {'transactionReference': 'X'}}),  # no checkoutUrl
            (200, None),
        ]
        for answer in cases:
            with self.assertRaises(GatewayError, msg=str(answer)):
                self.call(FakeHttp(LOGIN_OK, answer))

    def test_network_error_raises(self):
        with self.assertRaises(GatewayError):
            self.call(FakeHttp(LOGIN_OK, GatewayError("Could not reach the payment gateway.")))

    def test_bad_amount_is_refused_before_any_call(self):
        http = FakeHttp()
        with self.assertRaises(GatewayError):
            make(http).initialize(reference='r', amount='abc', customer_name='n', customer_email='e',
                                  description='d', redirect_url='u')
        self.assertEqual(http.calls, [])


class VerifyTests(unittest.TestCase):
    def test_reference_is_url_encoded_and_amounts_are_decimals(self):
        http = FakeHttp(LOGIN_OK, ok({'transactionReference': 'MNFY|20|001', 'paymentReference': 'CB-1',
                                      'paymentStatus': 'paid', 'amountPaid': '1500.00',
                                      'totalPayable': '1500.00', 'paymentMethod': 'ACCOUNT_TRANSFER'}))
        r = make(http).verify('MNFY|20|001')
        self.assertTrue(http.calls[1]['url'].endswith('/api/v2/transactions/MNFY%7C20%7C001'))
        self.assertEqual((r.status, r.amount_paid, r.amount_payable), ('PAID', Decimal('1500.00'), Decimal('1500.00')))
        self.assertIsInstance(r.amount_paid, Decimal)

    def test_pending_with_zero_amounts(self):
        r = make(FakeHttp(LOGIN_OK, ok({'paymentStatus': 'PENDING', 'amountPaid': '0.00', 'totalPayable': '0.00'}))).verify('X')
        self.assertEqual((r.status, r.amount_paid), ('PENDING', Decimal('0.00')))

    def test_malformed_amount_raises(self):
        with self.assertRaises(GatewayError):
            make(FakeHttp(LOGIN_OK, ok({'paymentStatus': 'PAID', 'amountPaid': 'lots'}))).verify('X')

    def test_empty_reference_raises(self):
        with self.assertRaises(GatewayError):
            make(FakeHttp()).verify('')

    def test_http_error_raises(self):
        with self.assertRaises(GatewayError):
            make(FakeHttp(LOGIN_OK, (404, {'requestSuccessful': False, 'responseMessage': 'not found'}))).verify('X')


class FakeGatewayTests(unittest.TestCase):
    """The fake must behave like the real thing, or later tests would prove nothing."""

    def test_round_trip(self):
        fake = FakeGateway()
        res = fake.initialize(reference='CB-1', amount=Decimal('500'), customer_name='n',
                              customer_email='e', description='d', redirect_url='u')
        self.assertEqual(fake.verify(res.gateway_reference).status, 'PENDING')
        fake.set_status(res.gateway_reference, 'PAID', Decimal('500'))
        raw, sig = fake.webhook(res.gateway_reference)
        self.assertTrue(fake.verify_signature(raw, sig))
        self.assertFalse(fake.verify_signature(raw + b' ', sig))
        payload = fake.parse_webhook(raw)
        self.assertEqual(payload['eventData']['paymentStatus'], 'PAID')
        self.assertEqual(fake.verify(res.gateway_reference).amount_paid, Decimal('500.00'))

    def test_can_simulate_outage(self):
        fake = FakeGateway()
        fake.verify_down = True
        with self.assertRaises(GatewayError):
            fake.verify('FAKE|000001')


if __name__ == '__main__':
    unittest.main()
