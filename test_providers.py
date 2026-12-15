"""Adapter tests: the Dojah and Paystack adapters are fed canned HTTP answers, so no network is used."""
import unittest

from providers import DojahVerification, HttpResult, PaystackPayments, ProviderError, ProviderNotConfigured

SELFIE = 'A' * 2000


class Recorder:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, method, url, headers, payload=None, timeout=30):
        self.calls.append((method, url, headers, payload))
        return self.answers.pop(0)


class DojahTests(unittest.TestCase):
    def dojah(self, *answers):
        http = Recorder(*answers)
        return DojahVerification('https://sandbox.dojah.io', 'app-id', 'secret', http=http), http

    def test_nin_lookup_uses_dojah_headers_and_finds_a_record(self):
        dojah, http = self.dojah(HttpResult(200, {'entity': {'first_name': 'X'}, 'reference_id': 'r1'}))
        result = dojah.check_identity('nin', '70123456789')
        self.assertEqual((result.outcome, result.reference), ('found', 'r1'))
        method, url, headers, _ = http.calls[0]
        self.assertEqual((method, url), ('GET', 'https://sandbox.dojah.io/api/v1/kyc/nin?nin=70123456789'))
        self.assertEqual(headers, {'AppId': 'app-id', 'Authorization': 'secret'})  # no "Bearer"

    def test_bad_number_is_refused_before_any_call(self):
        dojah, http = self.dojah()
        self.assertEqual(dojah.check_identity('bvn', '123').outcome, 'not_found')
        self.assertEqual(http.calls, [])

    def test_not_found_and_errors_are_told_apart(self):
        dojah, _ = self.dojah(HttpResult(404, {'error': 'NIN not found'}))
        self.assertEqual(dojah.check_identity('nin', '70123456789').outcome, 'not_found')
        dojah, _ = self.dojah(HttpResult(401, {}))
        result = dojah.check_identity('nin', '70123456789')
        self.assertEqual(result.outcome, 'error')
        self.assertIn('DOJAH_APP_ID', result.message)
        dojah, _ = self.dojah(HttpResult(0, {}, 'could not be reached (URLError)'))
        self.assertEqual(dojah.check_identity('bvn', '22222222222').outcome, 'error')

    def test_liveness_needs_a_live_face_that_matches(self):
        live = HttpResult(200, {'entity': {'liveness': {'liveness_check': True}}})
        match = HttpResult(200, {'entity': {'selfie_verification': {'match': True}}})
        dojah, http = self.dojah(live, match)
        self.assertEqual(dojah.check_liveness('nin', '70123456789', 'data:image/jpeg;base64,' + SELFIE).outcome, 'passed')
        self.assertEqual(http.calls[1][1], 'https://sandbox.dojah.io/api/v1/kyc/nin/verify')
        self.assertEqual(http.calls[1][3]['selfie_image'], SELFIE)  # data-URL prefix removed

        no_match = HttpResult(200, {'entity': {'selfie_verification': {'match': False}}})
        dojah, _ = self.dojah(live, no_match)
        self.assertEqual(dojah.check_liveness('nin', '70123456789', SELFIE).outcome, 'failed')
        spoof = HttpResult(200, {'entity': {'liveness': {'liveness_check': False}}})
        dojah, _ = self.dojah(spoof, match)
        self.assertEqual(dojah.check_liveness('nin', '70123456789', SELFIE).outcome, 'failed')


class PaystackTests(unittest.TestCase):
    def paystack(self, *answers):
        http = Recorder(*answers)
        return PaystackPayments('sk_test_x', http=http), http

    def test_live_keys_are_refused(self):
        with self.assertRaises(ProviderNotConfigured):
            PaystackPayments('sk_live_x')

    def test_salary_account_is_created_for_a_new_customer(self):
        account = {'account_number': '9930000001', 'account_name': 'PAYSPLIT/ADA', 'bank': {'name': 'Test Bank'}}
        paystack, http = self.paystack(HttpResult(200, {'status': True, 'data': {'customer_code': 'CUS_1'}}),
                                       HttpResult(200, {'status': True, 'data': account}))
        result = paystack.provision_salary_account(user_id=1, email='a@example.com', first_name='Ada', last_name='Obi', phone='')
        self.assertEqual((result.status, result.account_number, result.customer_code), ('Active', '9930000001', 'CUS_1'))
        self.assertEqual(http.calls[1][3]['preferred_bank'], 'test-bank')

    def test_retry_reads_back_an_account_that_already_exists(self):
        account = {'account_number': '9930000001', 'account_name': 'PAYSPLIT/ADA', 'bank': {'name': 'Test Bank'}, 'active': True}
        paystack, http = self.paystack(HttpResult(200, {'status': True, 'data': {'customer_code': 'CUS_1'}}),
                                       HttpResult(400, {'status': False, 'message': 'Customer already has a dedicated account'}),
                                       HttpResult(200, {'status': True, 'data': {'dedicated_accounts': [account]}}))
        result = paystack.provision_salary_account(user_id=1, email='a@example.com', first_name='Ada', last_name='Obi', phone='')
        self.assertEqual(result.status, 'Active')
        self.assertEqual(http.calls[2][1], 'https://api.paystack.co/customer/CUS_1')

    def test_verify_payment_checks_the_reference_and_answer(self):
        paystack, http = self.paystack(HttpResult(200, {'status': True, 'data': {'status': 'success', 'amount': 100}}))
        self.assertEqual(paystack.verify_payment('PS_abc')['amount'], 100)
        with self.assertRaises(ProviderError):
            paystack.verify_payment('../etc')
        paystack, _ = self.paystack(HttpResult(0, {}, 'could not be reached (URLError)'))
        with self.assertRaises(ProviderError):
            paystack.verify_payment('PS_abc')

    def test_bank_list_and_account_resolution(self):
        paystack,http=self.paystack(
            HttpResult(200,{'status':True,'data':[{'name':'Test Bank','code':'001','active':True}]}),
            HttpResult(200,{'status':True,'data':{'account_name':'Jane Doe','account_number':'1234567890'}}))
        self.assertEqual(paystack.list_banks(),[{'name':'Test Bank','code':'001','slug':None}])
        resolved=paystack.resolve_account(bank_code='001',account_number='1234567890')
        self.assertEqual(resolved['account_name'],'Jane Doe')
        self.assertIn('account_number=1234567890',http.calls[1][1])

    def test_transfer_uses_its_durable_reference_and_uncertain_errors_are_not_failed(self):
        reference='ps_'+'a'*32
        paystack,http=self.paystack(HttpResult(200,{'status':True,'data':{'status':'success','transfer_code':'TRF_1'}}))
        result=paystack.transfer(amount_kobo=500,recipient_code='RCP_1',idempotency_key=reference,reason='test')
        self.assertEqual(result['outcome'],'success')
        self.assertEqual(http.calls[0][3]['reference'],reference)
        paystack,_=self.paystack(HttpResult(0,{},'timeout'))
        self.assertEqual(paystack.transfer(amount_kobo=500,recipient_code='RCP_1',idempotency_key=reference,reason='test')['outcome'],'uncertain')


if __name__ == '__main__':
    unittest.main()
