"""API tests for PaySplit.

Supabase, Dojah and Paystack are replaced by in-memory fakes (see FakeSupabase, FakeVerification
and FakePayments), so the suite runs offline and never touches a real account or real money.
Run: python -m unittest discover -v
"""
import hashlib, hmac, json, os, sqlite3, tempfile, unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

os.environ['PAYSplit_DB'] = os.path.join(tempfile.mkdtemp(), 'paysplit_test.db')
os.environ['PAYSplit_REQUIRE_AUTH'] = '0'  # Demo fallback is permitted only by explicit test opt-in.
os.environ['PAYSplit_SEED_DEMO'] = '1'
os.environ['KYC_ENCRYPTION_KEY'] = 'S0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0s='
os.environ.pop('PAYSplit_ALLOW_SIMULATION_WEBHOOK', None)
os.environ.pop('PAYSplit_SIMULATION_TOKEN', None)
SIM_TOKEN = 'local-test-token-0123456789'

import app as app_module
import ledger
import providers
import storage
from contextlib import closing, contextmanager
from app import app, get_db as _get_db, init_db


@contextmanager
def get_db():
    """A committed, closed connection for test set-up."""
    with closing(_get_db()) as db, db:
        yield db
from money import percentage_amount_cents

TEST_PAYSTACK_KEY = 'sk_test_' + 'unit-test-only'
GOOD_NIN = '70123456789'
SELFIE = 'data:image/jpeg;base64,' + 'A' * 2000


def body(response) -> Any:
    data = response.get_json()
    return cast(Any, {} if data is None else data)


class FakeSupabase:
    """Stands in for Supabase Auth: signup, verify, password login and password change."""

    def __init__(self):
        self.users = {}

    def __call__(self, path, payload=None, *, access_token=None, method='POST'):
        payload = payload or {}
        if path == 'signup':
            self.users[payload['email']] = {'password': payload['password'], 'confirmed': False, 'meta': payload.get('data', {})}
            return {'user': {'id': 'sb-' + payload['email']}}
        if path == 'verify':
            user = self.users.get(payload['email'])
            if not user or payload['token'] != '123456':
                raise ValueError('Token has expired or is invalid')
            user['confirmed'] = True
            return {'user': {'id': 'sb-' + payload['email']}, 'access_token': 'token-' + payload['email']}
        if path.startswith('token?grant_type=password'):
            user = self.users.get(payload['email'])
            if not user or user['password'] != payload['password']:
                raise ValueError('Invalid login credentials')
            return {'user': {'id': 'sb-' + payload['email'], 'email_confirmed_at': '2026-01-01' if user['confirmed'] else None,
                             'user_metadata': user['meta']}, 'access_token': 'token-' + payload['email']}
        if path == 'user' and method == 'PUT':
            email = access_token.removeprefix('token-')
            self.users[email]['password'] = payload['password']
            return {'id': 'sb-' + email}
        if path in ('resend',) or path.startswith('recover'):
            return {}
        raise AssertionError(f'unexpected Supabase call {path}')


class FakeVerification:
    name = 'dojah'

    def __init__(self):
        self.calls = []

    def check_identity(self, id_type, id_number):
        self.calls.append(('identity', id_type))
        if id_number == GOOD_NIN:
            return providers.IdentityResult('found', reference='ref-1')
        return providers.IdentityResult('not_found', 'We could not find that NIN. Check the number and try again.')

    def check_liveness(self, id_type, id_number, selfie):
        self.calls.append(('liveness', id_type, id_number))
        if 'SPOOF' in selfie:
            return providers.LivenessResult('failed', 'The liveness check did not pass.')
        return providers.LivenessResult('passed')


class FakePayments:
    name = 'paystack'

    def __init__(self):
        self.payments = {}  # reference -> what Paystack's verify endpoint would answer
        self.provisioned = 0
        self.transfer_result = {'outcome':'uncertain','reason':'connection timed out'}
        self.lookup_result = {'found':None,'reason':'provider still unavailable'}
        self.transfer_calls = []

    def provision_salary_account(self, *, user_id, email, first_name, last_name, phone):
        self.provisioned += 1
        return providers.ProvisionResult('Active', f'CUS_{user_id}', f'90{user_id:08d}', f'PAYSPLIT/{first_name.upper()}', 'Test Bank')

    def create_test_checkout(self, *, email, amount_kobo, reference, callback_url, metadata):
        self.payments[reference] = {'reference': reference, 'status': 'abandoned', 'amount': amount_kobo, 'currency': 'NGN', 'customer': {'email': email}}
        return f'https://checkout.example.test/{reference}'

    def pay(self, reference):
        self.payments[reference]['status'] = 'success'

    def verify_payment(self, reference):
        if reference not in self.payments:
            raise providers.ProviderError('Transaction reference not found.')
        return dict(self.payments[reference])

    def list_banks(self): return [{'name':'Test Bank','code':'001'}]
    def resolve_account(self, *, bank_code, account_number): return {'ok':True,'account_name':'Jane Doe','account_number':account_number}
    def create_recipient(self, *, name, account_number, bank_code): return {'ok':True,'recipient_code':'RCP_test'}
    def transfer(self, *, amount_kobo, recipient_code, idempotency_key, reason):
        self.transfer_calls.append(idempotency_key)
        return dict(self.transfer_result)
    def get_transfer(self, idempotency_key): return dict(self.lookup_result)


class Base(unittest.TestCase):
    counter = 0

    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.supabase = FakeSupabase()
        self.verification = FakeVerification()
        self.payments = FakePayments()
        providers.set_providers(self.verification, self.payments)
        patches = [patch.object(app_module, 'supabase_request', self.supabase),
                   patch.object(app_module, 'supabase_config', lambda: ('https://supabase.example.test', 'publishable')),
                   patch.dict(os.environ, {'PAYSTACK_SECRET_KEY': TEST_PAYSTACK_KEY,
                                           'KYC_ENCRYPTION_KEY': 'S0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0s='})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(providers.set_providers)
        self.client = app.test_client()

    def payload(self):
        return {'name': 'Test flow', 'salary': 600000, 'destination_name': 'Everyday account', 'destination_percentage': 15,
                'savings': 200000, 'frequency': 'Monthly',
                'beneficiaries': [{'name': 'Mum', 'amount': 100000}, {'name': 'Brother', 'amount': 50000}]}

    def sign_up(self, client=None, name='Test User'):
        """Register and verify a brand-new user; the client is signed in as them afterwards."""
        client = client or self.client
        Base.counter += 1
        email = f'user{Base.counter}-{os.getpid()}@example.com'
        r = client.post('/api/auth/register', json={'email': email, 'name': name, 'password': 'strong-password'})
        self.assertEqual(r.status_code, 201, body(r))
        r = client.post('/api/auth/verify', json={'email': email, 'token': '123456'})
        self.assertEqual(r.status_code, 200, body(r))
        return body(r)['user']

    def verify_identity(self, client=None):
        client = client or self.client
        r = client.post('/api/kyc/identity', json={'id_type': 'nin', 'id_number': GOOD_NIN})
        self.assertEqual(r.status_code, 200, body(r))
        r = client.post('/api/kyc/liveness', json={'id_type': 'nin', 'id_number': GOOD_NIN, 'selfie': SELFIE})
        self.assertEqual(r.status_code, 200, body(r))
        return body(r)

    def simulate_salary(self, email, amount, event):
        with patch.dict(os.environ, {'PAYSplit_ALLOW_SIMULATION_WEBHOOK': '1', 'PAYSplit_SIMULATION_TOKEN': SIM_TOKEN}):
            return self.client.post('/api/payins/webhook', json={'event_id': event, 'email': email, 'amount': amount},
                                    headers={'X-Simulation-Token': SIM_TOKEN})

    def signed(self, payload):
        raw = json.dumps(payload).encode()
        sig = hmac.new(TEST_PAYSTACK_KEY.encode(), raw, hashlib.sha512).hexdigest()
        return raw, {'x-paystack-signature': sig, 'Content-Type': 'application/json'}

    def balances(self):
        return {a['label']: a['balance'] for a in body(self.client.get('/api/balances'))['accounts']}


class PlanTests(Base):
    def test_create_plan_calculates_remaining_balance(self):
        r = self.client.post('/api/plans', json=self.payload())
        self.assertEqual(r.status_code, 201)
        self.assertEqual(body(r)['total_allocated'], 440000)
        self.assertEqual(body(r)['remaining_balance'], 160000)
        self.assertEqual(body(r)['total_allocated_kobo'], 44_000_000)
        self.assertEqual([i['priority'] for i in body(r)['items']], [1, 2, 3, 4])

    def test_rejects_over_budget_plan(self):
        p = self.payload()
        p['savings'] = 500000
        r = self.client.post('/api/plans', json=p)
        self.assertEqual(r.status_code, 400)
        self.assertIn('exceed', body(r)['error'])

    def test_rejects_malformed_request_body(self):
        r = self.client.post('/api/plans', json=['not', 'an', 'object'])
        self.assertEqual(r.status_code, 400)
        self.assertIn('JSON object', body(r)['error'])

    def test_rejects_non_finite_salary(self):
        p = self.payload()
        p['salary'] = 'NaN'
        r = self.client.post('/api/plans', json=p)
        self.assertEqual(r.status_code, 400)
        self.assertIn('finite', body(r)['error'])

    def test_rejects_non_object_beneficiary(self):
        p = self.payload()
        p['beneficiaries'] = ['not an object']
        r = self.client.post('/api/plans', json=p)
        self.assertEqual(r.status_code, 400)
        self.assertIn('beneficiary', body(r)['error'].lower())

    def test_rejects_bad_priority_and_duplicate_destination(self):
        p = self.payload()
        p['savings_priority'] = 11
        self.assertIn('1 (runs first) to 10', body(self.client.post('/api/plans', json=p))['error'])
        p = self.payload()
        p['beneficiaries'].append({'name': 'mum', 'amount': 1000})
        self.assertIn('appears twice', body(self.client.post('/api/plans', json=p))['error'])

    def test_percentage_allocation_rounds_down_at_half_kobo(self):
        self.assertEqual(percentage_amount_cents(1, 5000), 0)
        self.assertEqual(percentage_amount_cents(3, 5000), 1)

    def test_private_endpoints_deny_anonymous_access_when_auth_required(self):
        client = app.test_client()
        with patch.dict(os.environ, {'PAYSplit_REQUIRE_AUTH': '1'}):
            self.assertEqual(client.get('/api/plans').status_code, 401)
            self.assertEqual(client.get('/api/balances').status_code, 401)

    def test_landing_auth_routes_render_the_pdf_auth_screens(self):
        login = self.client.get('/login')
        signup = self.client.get('/get-started')
        self.assertEqual(login.status_code, 200)
        self.assertIn(b'auth-flow.css', login.data)
        self.assertIn(b'Welcome back!', login.data)
        self.assertEqual(signup.status_code, 200)
        self.assertIn(b'Create an account', signup.data)
        self.assertIn(b'auth-register-phone', signup.data)
        self.assertIn(b'6-digit code', signup.data)


class AuthAndOwnershipTests(Base):
    def test_login_remember_option_controls_permanent_session(self):
        email = 'remember-session@example.com'
        self.assertEqual(self.client.post('/api/auth/register', json={'email': email, 'name': 'Remember User', 'phone': '+234 800 000 0000', 'password': 'strong-password'}).status_code, 201)
        self.assertEqual(self.client.post('/api/auth/verify', json={'email': email, 'token': '123456'}).status_code, 200)
        self.assertEqual(body(self.client.get('/api/auth/me'))['user']['phone'], '+234 800 000 0000')
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login', json={'email': email, 'password': 'strong-password', 'remember': True}).status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertTrue(sess.permanent)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login', json={'email': email, 'password': 'strong-password'}).status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertFalse(sess.permanent)

    def test_unverified_email_cannot_sign_in(self):
        self.client.post('/api/auth/register', json={'email': 'unverified@example.com', 'name': 'U', 'password': 'strong-password'})
        self.assertEqual(self.client.post('/api/auth/login', json={'email': 'unverified@example.com', 'password': 'strong-password'}).status_code, 403)

    def test_fresh_database_has_no_seeded_demo_user_by_default(self):
        path = Path(tempfile.mkdtemp()) / 'fresh.db'
        with patch.object(app_module, 'DB_PATH', path), patch.dict(os.environ, {'PAYSplit_SEED_DEMO': '0'}):
            app_module.init_db()
            with closing(app_module.get_db()) as db:
                self.assertIsNone(db.execute('SELECT id FROM users WHERE email=?', ('demo@paysplit.local',)).fetchone())
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], storage.SCHEMA_VERSION)

    def test_admin_user_views_are_role_gated_and_scoped(self):
        user = self.sign_up(name='Target User')
        self.assertEqual(self.client.get('/api/admin/users').status_code, 403)
        with get_db() as db:
            db.execute("UPDATE users SET role='admin' WHERE id=?", (user['id'],))
        rows = body(self.client.get('/api/admin/users?q=' + user['email']))
        self.assertEqual(len(rows), 1)
        detail = self.client.get(f"/api/admin/users/{user['id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(body(detail)['user']['email'], user['email'])
        self.assertEqual(self.client.get('/admin/users').status_code, 200)
        self.assertTrue(body(self.client.get('/api/admin/overview'))['ledger_balanced'])

    def test_users_cannot_read_or_edit_each_others_plans(self):
        self.sign_up()
        pid = body(self.client.post('/api/plans', json=self.payload()))['id']
        self.client.post('/api/auth/logout')
        self.sign_up()
        self.assertEqual(body(self.client.get('/api/plans')), [])
        self.assertEqual(self.client.get(f'/api/plans/{pid}/preview').status_code, 404)
        self.assertEqual(self.client.put(f'/api/plans/{pid}', json=self.payload()).status_code, 404)

    def test_profile_and_password_settings_persist(self):
        user = self.sign_up(name='Settings User')
        r = self.client.put('/api/auth/profile', json={'name': 'Updated Name', 'phone': '+234 800 000 0000'})
        self.assertEqual(r.status_code, 200)
        me = body(self.client.get('/api/auth/me'))['user']
        self.assertEqual((me['name'], me['phone']), ('Updated Name', '+234 800 000 0000'))
        self.assertEqual(self.client.post('/api/auth/password', json={'current_password': 'wrong-password', 'new_password': 'stronger-password'}).status_code, 401)
        self.assertEqual(self.client.post('/api/auth/password', json={'current_password': 'strong-password', 'new_password': 'stronger-password'}).status_code, 200)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login', json={'email': user['email'], 'password': 'stronger-password'}).status_code, 200)


class KycTests(Base):
    def test_identity_then_selfie_approves_and_opens_salary_account(self):
        self.sign_up()
        self.assertEqual(body(self.client.get('/api/kyc'))['status'], 'Not started')
        r = self.client.post('/api/kyc/liveness', json={'id_type': 'nin', 'id_number': GOOD_NIN, 'selfie': SELFIE})
        self.assertEqual(r.status_code, 409)  # selfie before the ID check is refused
        result = self.verify_identity()
        self.assertEqual(result['status'], 'Approved')
        self.assertEqual(result['id_last4'], GOOD_NIN[-4:])
        self.assertEqual(result['salary_account']['status'], 'Active')
        account = body(self.client.get('/api/collection-account'))
        self.assertTrue(account['account_number'].startswith('90'))
        with get_db() as db:  # the full NIN is never stored
            dump = '\n'.join(db.iterdump())
        self.assertNotIn(GOOD_NIN, dump)

    def test_unknown_id_and_failed_liveness_need_action(self):
        self.sign_up()
        r = self.client.post('/api/kyc/identity', json={'id_type': 'nin', 'id_number': '12345678901'})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(body(r)['status'], 'Action required')
        self.client.post('/api/kyc/identity', json={'id_type': 'nin', 'id_number': GOOD_NIN})
        r = self.client.post('/api/kyc/liveness', json={'id_type': 'nin', 'id_number': GOOD_NIN, 'selfie': SELFIE + 'SPOOF'})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(body(r)['status'], 'Action required')
        self.assertEqual(self.payments.provisioned, 0)

    def test_liveness_uses_the_exact_encrypted_id_and_caps_failed_attempts(self):
        self.sign_up()
        self.client.post('/api/kyc/identity', json={'id_type': 'nin', 'id_number': GOOD_NIN})
        for attempt in range(5):
            response = self.client.post('/api/kyc/liveness', json={'id_type': 'nin', 'id_number': '99123456789', 'selfie': SELFIE + 'SPOOF'})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(body(response)['attempts_left'], max(0, 4-attempt))
        self.assertEqual(body(response)['status'], 'Pending review')
        calls_before = len(self.verification.calls)
        locked = self.client.post('/api/kyc/liveness', json={'id_type': 'nin', 'id_number': GOOD_NIN, 'selfie': SELFIE})
        self.assertEqual(locked.status_code, 409)
        self.assertEqual(len(self.verification.calls), calls_before)
        liveness_ids = [call[2] for call in self.verification.calls if call[0] == 'liveness']
        self.assertEqual(liveness_ids, [GOOD_NIN] * 5)

    def test_salary_account_and_funding_need_kyc(self):
        self.sign_up()
        self.assertEqual(self.client.post('/api/collection-account').status_code, 403)
        self.assertEqual(self.client.post('/api/paystack/initialize', json={'amount': 5000}).status_code, 403)

    def test_missing_provider_keys_give_a_clear_503(self):
        self.sign_up()
        providers.set_providers()
        with patch.dict(os.environ, {'DOJAH_APP_ID': '', 'DOJAH_SECRET_KEY': ''}):
            r = self.client.post('/api/kyc/identity', json={'id_type': 'nin', 'id_number': GOOD_NIN})
        self.assertEqual(r.status_code, 503)
        self.assertIn('DOJAH_APP_ID', body(r)['error'])


class SplitFlowTests(Base):
    def ready_user(self):
        user = self.sign_up()
        self.verify_identity()
        plan = body(self.client.post('/api/plans', json=self.payload()))
        return user, plan

    def test_confirmed_salary_is_split_automatically_with_a_balanced_ledger(self):
        user, plan = self.ready_user()
        r = self.simulate_salary(user['email'], 600000, 'evt-auto-1')
        self.assertEqual(r.status_code, 201, body(r))
        self.assertTrue(body(r)['split'])
        tx = body(self.client.get('/api/transactions'))[0]
        self.assertEqual((tx['status'], tx['trigger'], tx['total_allocated'], tx['remaining_balance']), ('Successful', 'automatic', 440000, 160000))
        led = body(self.client.get(f"/api/transactions/{tx['id']}/ledger"))
        self.assertTrue(led['balanced'])
        self.assertEqual(led['debit_total_kobo'], led['credit_total_kobo'])
        self.assertEqual({e['kind'] for e in led['entries']}, {'salary_received', 'split_allocation'})
        self.assertEqual(self.balances(), {'Salary account': 160000, 'Savings': 200000, 'Pot: everyday account': 90000,
                                           'Awaiting beneficiary payout': 150000})
        self.assertEqual(self.client.get(f"/api/receipts/{tx['id']}").status_code, 200)

    def test_short_salary_follows_priority_and_skips_what_does_not_fit(self):
        user, plan = self.ready_user()
        self.simulate_salary(user['email'], 250000, 'evt-short-1')
        tx = body(self.client.get('/api/transactions'))[0]
        self.assertEqual(tx['status'], 'Partially Completed')
        items = {i['label']: i for i in tx['breakdown']}
        self.assertEqual(items['Savings']['amount'], 200000)                 # priority 1
        self.assertEqual(items['Everyday account']['amount'], 37500)         # 15% of the actual 250,000
        self.assertEqual(items['Mum']['skip_label'], 'Skipped - Insufficient Funds')
        self.assertEqual((items['Mum']['requested'], items['Mum']['available']), (100000, 12500))
        self.assertEqual(items['Brother']['outcome'], 'skipped')
        self.assertEqual(tx['remaining_balance'], 12500)
        self.assertEqual(self.balances()['Salary account'], 12500)

    def test_replayed_payment_event_is_recorded_once(self):
        user, plan = self.ready_user()
        self.assertEqual(self.simulate_salary(user['email'], 600000, 'evt-dup').status_code, 201)
        again = self.simulate_salary(user['email'], 600000, 'evt-dup')
        self.assertEqual(again.status_code, 200)
        self.assertTrue(body(again)['duplicate'])
        self.assertEqual(len(body(self.client.get('/api/transactions'))), 1)
        self.assertEqual(self.balances()['Salary account'], 160000)

    def test_simulation_intake_is_off_by_default(self):
        user, plan = self.ready_user()
        r = self.client.post('/api/payins/webhook', json={'event_id': 'x', 'email': user['email'], 'amount': 1000})
        self.assertEqual(r.status_code, 503)

    def test_simulation_intake_needs_the_shared_token(self):
        user, plan = self.ready_user()
        send = lambda **headers: self.client.post('/api/payins/webhook', headers=headers,
                                                  json={'event_id': 'tok-1', 'email': user['email'], 'amount': 1000})
        with patch.dict(os.environ, {'PAYSplit_ALLOW_SIMULATION_WEBHOOK': '1'}):
            self.assertEqual(send().status_code, 503)                      # switched on, but no token set
        with patch.dict(os.environ, {'PAYSplit_ALLOW_SIMULATION_WEBHOOK': '1', 'PAYSplit_SIMULATION_TOKEN': 'short'}):
            self.assertEqual(send(**{'X-Simulation-Token': 'short'}).status_code, 503)   # token too short to be safe
        with patch.dict(os.environ, {'PAYSplit_ALLOW_SIMULATION_WEBHOOK': '1', 'PAYSplit_SIMULATION_TOKEN': SIM_TOKEN}):
            self.assertEqual(send().status_code, 401)
            self.assertEqual(send(**{'X-Simulation-Token': 'wrong-token-0123456789'}).status_code, 401)
            self.assertEqual(send(**{'X-Simulation-Token': SIM_TOKEN}).status_code, 201)
        self.assertEqual(len(body(self.client.get('/api/transactions'))), 1)

    def test_first_savings_wallet_shows_the_plan_savings(self):
        user, plan = self.ready_user()
        first = body(self.client.post('/api/wallets', json={'name': 'Rainy day', 'category': 'Savings'}))
        second = body(self.client.post('/api/wallets', json={'name': 'House fund', 'category': 'Savings'}))
        pot = body(self.client.post('/api/wallets', json={'name': 'Everyday account', 'category': 'Bills'}))
        self.assertEqual(self.simulate_salary(user['email'], 600000, 'evt-wallet-1').status_code, 201)
        wallets = {w['id']: w['balance'] for w in body(self.client.get('/api/wallets'))}
        self.assertEqual(wallets[first['id']], 200000)   # the plan's savings
        self.assertEqual(wallets[second['id']], 0)       # counted once, not twice
        self.assertEqual(wallets[pot['id']], 90000)      # 15% destination pot, matched by name

    def test_plan_list_marks_the_plan_that_runs_automatically(self):
        user, older = self.ready_user()
        newer = body(self.client.post('/api/plans', json={**self.payload(), 'name': 'Second flow'}))
        flags = {p['id']: p['runs_automatically'] for p in body(self.client.get('/api/plans'))}
        self.assertEqual(flags, {older['id']: False, newer['id']: True})
        self.client.put(f"/api/plans/{older['id']}", json=self.payload())   # editing makes it the latest
        flags = {p['id']: p['runs_automatically'] for p in body(self.client.get('/api/plans'))}
        self.assertEqual(flags, {older['id']: True, newer['id']: False})
        self.simulate_salary(user['email'], 600000, 'evt-auto-plan')
        self.assertEqual(body(self.client.get('/api/transactions'))[0]['plan_name'], 'Test flow')

    def test_admin_views_show_real_salary_values(self):
        admin = self.sign_up(name='Admin')
        with get_db() as db:
            db.execute("UPDATE users SET role='admin' WHERE id=?", (admin['id'],))
        target_client = app.test_client()
        target = self.sign_up(target_client, name='Paid User')
        self.verify_identity(target_client)
        target_client.post('/api/plans', json={**self.payload(), 'beneficiaries': [
            {'name': 'Mum', 'amount': 100000, 'bank_name': 'Test Bank', 'account_number': '0123456789'}]})
        self.assertEqual(self.simulate_salary(target['email'], 600000, 'evt-admin-1').status_code, 201)
        row = body(self.client.get('/api/admin/users?q=' + target['email']))[0]
        self.assertEqual((row['total_paid'], row['last_salary'], row['salary_account_status']), (600000, 600000, 'Active'))
        self.assertTrue(row['last_paid_at'])
        self.assertNotIn('salary_account_number', row)
        stats = body(self.client.get('/api/admin/overview'))
        self.assertGreaterEqual(stats['total_salary_paid'], 600000)
        self.assertGreaterEqual(stats['verified'], 1)
        detail = body(self.client.get(f"/api/admin/users/{target['id']}"))
        self.assertEqual(detail['beneficiaries'][0]['account_last4'], '6789')
        self.assertNotIn('0123456789', json.dumps(detail['beneficiaries']))
        self.assertTrue(detail['plans'][0]['runs_automatically'])

    def test_salary_before_kyc_waits_then_run_now_splits_it_once(self):
        user = self.sign_up()
        pid = body(self.client.post('/api/plans', json=self.payload()))['id']
        self.simulate_salary(user['email'], 600000, 'evt-wait-1')
        self.assertEqual(body(self.client.get('/api/transactions')), [])     # gate: no split before KYC
        preview = body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertFalse(preview['can_run'])
        r = self.client.post(f'/api/plans/{pid}/execute', json={'plan_version': preview['plan']['plan_version'], 'payin_id': preview['payin']['id']})
        self.assertEqual(r.status_code, 403)

        self.verify_identity()
        preview = body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertTrue(preview['can_run'])
        self.assertEqual(preview['split']['total_allocated'], 440000)
        run = {'plan_version': preview['plan']['plan_version'], 'payin_id': preview['payin']['id']}
        first = self.client.post(f'/api/plans/{pid}/execute', json=run)
        self.assertEqual(first.status_code, 200, body(first))
        self.assertEqual(body(first)['transaction']['trigger'], 'manual')
        self.assertEqual(self.client.post(f'/api/plans/{pid}/execute', json=run).status_code, 409)
        self.assertEqual(self.balances()['Salary account'], 160000)

    def test_run_now_needs_confirmed_money_and_a_fresh_preview(self):
        user, plan = self.ready_user()
        pid = plan['id']
        preview = body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertIsNone(preview['payin'])
        self.assertFalse(preview['can_run'])
        self.assertEqual(self.client.post(f'/api/plans/{pid}/execute', json={}).status_code, 400)
        # Money that arrived and was split automatically is not split again by Run Now.
        self.simulate_salary(user['email'], 600000, 'evt-fresh-1')
        self.assertIsNone(body(self.client.get(f'/api/plans/{pid}/preview'))['payin'])
        # A confirmed payment waiting for Run Now; then the plan is edited after preview.
        with get_db() as db:
            payin_id = db.execute("INSERT INTO payins(user_id,provider,provider_event_id,reference,amount_kobo,status,source,received_at,confirmed_at)"
                                  " VALUES(?,'simulation','manual-1','manual-1',1000000,'Confirmed','simulation','2026-01-01','2026-01-01')",
                                  (user['id'],)).lastrowid
            ledger.post_journal(db, reference=f'salary_received:payin:{payin_id}', kind='salary_received', user_id=user['id'], payin_id=payin_id,
                                description='test', created_at='2026-01-01', postings=ledger.transfer(ledger.SETTLEMENT, ledger.salary_account(user['id']), 1000000))
        preview = body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertEqual(preview['payin']['id'], payin_id)
        p = self.payload()
        p['savings'] = 200000.01
        self.client.put(f'/api/plans/{pid}', json=p)
        r = self.client.post(f'/api/plans/{pid}/execute', json={'plan_version': preview['plan']['plan_version'], 'payin_id': payin_id})
        self.assertEqual(r.status_code, 409)
        self.assertIn('changed after preview', body(r)['error'])
        fresh = body(self.client.get(f'/api/plans/{pid}/preview'))['plan']['plan_version']
        self.assertEqual(self.client.post(f'/api/plans/{pid}/execute', json={'plan_version': fresh, 'payin_id': payin_id + 999}).status_code, 409)
        self.assertEqual(self.client.post(f'/api/plans/{pid}/execute', json={'plan_version': fresh, 'payin_id': payin_id}).status_code, 200)

    def test_other_users_cannot_see_runs_or_ledgers(self):
        user, plan = self.ready_user()
        self.simulate_salary(user['email'], 600000, 'evt-iso-1')
        tid = body(self.client.get('/api/transactions'))[0]['id']
        other = app.test_client()
        self.sign_up(other)
        self.assertEqual(other.get(f'/api/transactions/{tid}/ledger').status_code, 404)
        self.assertEqual(other.get(f'/api/receipts/{tid}').status_code, 404)
        self.assertEqual(body(other.get('/api/transactions')), [])

    def test_statement_csv_lists_ledger_movements(self):
        user, plan = self.ready_user()
        self.simulate_salary(user['email'], 600000, 'evt-csv-1')
        r = self.client.get('/api/statements.csv')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, 'text/csv')
        text = r.get_data(as_text=True)
        self.assertIn('Money in (NGN)', text)
        self.assertIn('salary_received', text)
        self.assertIn('600000.00', text)
        self.assertEqual(self.client.get('/api/statements.csv?month=bad').status_code, 400)
        self.assertEqual(body(self.client.get('/api/statements'))[0]['total_allocated'], 440000)


class PaystackTests(Base):
    def test_webhook_rejects_a_bad_signature(self):
        r = self.client.post('/api/paystack/webhook', data=b'{"event":"charge.success"}', headers={'x-paystack-signature': 'nope'})
        self.assertEqual(r.status_code, 401)

    def test_checkout_payment_is_confirmed_by_verify_and_split_once(self):
        user = self.sign_up()
        self.verify_identity()
        self.client.post('/api/plans', json=self.payload())
        ref = body(self.client.post('/api/paystack/initialize', json={'amount': 600000}))['reference']
        event = {'event': 'charge.success', 'data': {'id': 501, 'reference': ref, 'amount': 60_000_000}}
        raw, headers = self.signed(event)
        # Paystack's verify endpoint does not say success yet: nothing is recorded, and the event can be retried.
        self.assertEqual(self.client.post('/api/paystack/webhook', data=raw, headers=headers).status_code, 409)
        self.payments.pay(ref)
        r = self.client.post('/api/paystack/webhook', data=raw, headers=headers)
        self.assertEqual(r.status_code, 200, body(r))
        self.assertTrue(body(r)['split'])
        self.assertTrue(body(self.client.post('/api/paystack/webhook', data=raw, headers=headers))['duplicate'])
        self.assertEqual(self.client.get(f'/paystack/callback?reference={ref}').status_code, 302)
        self.assertEqual(len(body(self.client.get('/api/transactions'))), 1)

    def test_webhook_refuses_an_amount_that_does_not_match(self):
        user = self.sign_up()
        self.verify_identity()
        ref = body(self.client.post('/api/paystack/initialize', json={'amount': 5000}))['reference']
        self.payments.pay(ref)
        self.payments.payments[ref]['amount'] = 1  # Paystack says a different amount was paid
        raw, headers = self.signed({'event': 'charge.success', 'data': {'id': 777, 'reference': ref}})
        self.assertEqual(self.client.post('/api/paystack/webhook', data=raw, headers=headers).status_code, 400)
        self.assertEqual(self.balances()['Salary account'], 0)

    def test_transfer_into_the_salary_account_is_recorded_as_salary(self):
        user = self.sign_up()
        self.verify_identity()
        self.client.post('/api/plans', json=self.payload())
        code = f"CUS_{user['id']}"
        self.payments.payments['TRF_1'] = {'id': 9001, 'reference': 'TRF_1', 'status': 'success', 'amount': 60_000_000,
                                           'currency': 'NGN', 'customer': {'customer_code': code}}
        raw, headers = self.signed({'event': 'charge.success', 'data': {'id': 9001, 'reference': 'TRF_1', 'channel': 'dedicated_nuban', 'customer': {'customer_code': code}}})
        r = self.client.post('/api/paystack/webhook', data=raw, headers=headers)
        self.assertEqual(r.status_code, 200, body(r))
        self.assertEqual(body(self.client.get('/api/transactions'))[0]['status'], 'Successful')

    def test_unrelated_card_charge_for_salary_customer_is_ignored(self):
        user = self.sign_up()
        self.verify_identity()
        code = f"CUS_{user['id']}"
        self.payments.payments['CARD_1'] = {'id': 9002, 'reference': 'CARD_1', 'status': 'success', 'amount': 60_000_000,
                                            'currency': 'NGN', 'customer': {'customer_code': code}}
        raw, headers = self.signed({'event': 'charge.success', 'data': {'id': 9002, 'reference': 'CARD_1', 'channel': 'card', 'customer': {'customer_code': code}}})
        response = self.client.post('/api/paystack/webhook', data=raw, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(body(response)['ignored'])
        self.assertEqual(self.client.get('/api/transactions').get_json(), [])
        with get_db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM payins WHERE reference='CARD_1'").fetchone()[0], 0)

    def test_admin_pay_in_only_for_verified_users_with_an_account(self):
        admin = self.sign_up(name='Admin')
        with get_db() as db:
            db.execute("UPDATE users SET role='admin' WHERE id=?", (admin['id'],))
        target_client = app.test_client()
        target = self.sign_up(target_client)
        r = self.client.post('/api/admin/payins/initialize', json={'user_id': target['id'], 'amount': 5000})
        self.assertEqual(r.status_code, 409)
        self.verify_identity(target_client)
        r = self.client.post('/api/admin/payins/initialize', json={'user_id': target['id'], 'amount': 5000})
        self.assertEqual(r.status_code, 200, body(r))
        self.assertTrue(body(r)['reference'].startswith('PS_ADMIN_'))
        options = {u['id']: u for u in body(self.client.get('/api/admin/payins/options'))}
        self.assertTrue(options[target['id']]['eligible'])


class LedgerTests(Base):
    def test_ledger_rows_cannot_be_changed_or_deleted(self):
        user = self.sign_up()
        self.verify_identity()
        self.client.post('/api/plans', json=self.payload())
        self.simulate_salary(user['email'], 600000, 'evt-immutable-1')
        with closing(_get_db()) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('UPDATE ledger_postings SET amount_kobo=1')
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('DELETE FROM ledger_journals')
            self.assertEqual(ledger.trial_balance(db), 0)

    def test_unbalanced_journal_is_refused(self):
        with self.assertRaises(ledger.LedgerError):
            ledger.check_journal('test:x', [ledger.Posting('user:1:salary', 'debit', 100), ledger.Posting('user:1:savings', 'credit', 99)])
        with self.assertRaises(ledger.LedgerError):
            ledger.check_journal('test:y', [ledger.Posting('user:1:salary', 'debit', 1.5), ledger.Posting('user:1:savings', 'credit', 1.5)])


OLD_SCHEMA = '''
CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,name TEXT NOT NULL,password_hash TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'user',email_verified INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,phone TEXT NOT NULL DEFAULT '');
CREATE TABLE plans(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL DEFAULT 1,name TEXT NOT NULL,salary REAL NOT NULL,destination_name TEXT NOT NULL,destination_percentage REAL NOT NULL DEFAULT 0,savings REAL NOT NULL DEFAULT 0,frequency TEXT NOT NULL DEFAULT 'Monthly',beneficiaries_json TEXT NOT NULL DEFAULT '[]',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
CREATE TABLE transactions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL DEFAULT 1,plan_id INTEGER,cycle_key TEXT,plan_name TEXT NOT NULL,salary REAL NOT NULL,total_allocated REAL NOT NULL,remaining_balance REAL NOT NULL,breakdown_json TEXT NOT NULL,status TEXT NOT NULL,executed_at TEXT NOT NULL,payin_id INTEGER,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE SET NULL);
CREATE TABLE ledger_entries(id INTEGER PRIMARY KEY AUTOINCREMENT,transaction_id INTEGER NOT NULL,user_id INTEGER NOT NULL DEFAULT 1,plan_id INTEGER,account_kind TEXT NOT NULL,account_ref TEXT NOT NULL,direction TEXT NOT NULL,amount_kobo INTEGER NOT NULL,entry_type TEXT NOT NULL,metadata_json TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL,FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT);
CREATE TABLE kyc_profiles(user_id INTEGER PRIMARY KEY,status TEXT NOT NULL DEFAULT 'Not started',provider TEXT,reference TEXT,updated_at TEXT NOT NULL);
CREATE TABLE collection_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL UNIQUE,provider TEXT NOT NULL DEFAULT 'simulation',account_number TEXT NOT NULL UNIQUE,account_name TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'Active',created_at TEXT NOT NULL);
CREATE TABLE payins(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,provider_event_id TEXT NOT NULL UNIQUE,amount REAL NOT NULL,status TEXT NOT NULL,reference TEXT NOT NULL,received_at TEXT NOT NULL,plan_id INTEGER,source TEXT NOT NULL DEFAULT 'user');
CREATE TABLE wallets(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,name TEXT NOT NULL,category TEXT NOT NULL,target REAL,balance REAL NOT NULL DEFAULT 0,created_at TEXT NOT NULL);
CREATE TABLE notifications(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,kind TEXT NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,read_at TEXT,created_at TEXT NOT NULL);
CREATE TABLE setup_checklist(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,item_key TEXT NOT NULL,completed INTEGER NOT NULL DEFAULT 0,completed_at TEXT,UNIQUE(user_id,item_key));
CREATE TABLE receipts(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,transaction_id INTEGER NOT NULL UNIQUE,receipt_number TEXT NOT NULL UNIQUE,created_at TEXT NOT NULL,FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT);
'''


class MigrationTests(unittest.TestCase):
    def test_old_float_database_is_upgraded_to_kobo_once(self):
        path = Path(tempfile.mkdtemp()) / 'old.db'
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        db.executescript(OLD_SCHEMA)
        db.execute("INSERT INTO users(id,email,name,password_hash,email_verified,created_at) VALUES(1,'a@example.com','A','x',1,'2026-01-01')")
        db.execute("INSERT INTO plans(id,user_id,name,salary,destination_name,destination_percentage,savings,beneficiaries_json,created_at,updated_at)"
                   " VALUES(1,1,'Old',600000.1,'Bills',12.5,200000.07,?,'2026-01-01','2026-01-01')",
                   (json.dumps([{'name': 'Mum', 'amount': 1000.29}]),))
        db.execute("INSERT INTO transactions(id,user_id,plan_id,plan_name,salary,total_allocated,remaining_balance,breakdown_json,status,executed_at)"
                   " VALUES(1,1,1,'Old',600000.1,276000.1,324000,'[]','Completed','2026-01-02')")
        db.execute("INSERT INTO receipts(user_id,transaction_id,receipt_number,created_at) VALUES(1,1,'PS-1','2026-01-02')")
        db.execute("INSERT INTO kyc_profiles(user_id,status,provider,updated_at) VALUES(1,'In progress','simulation','2026-01-01')")
        db.execute("INSERT INTO collection_accounts(user_id,account_number,account_name,created_at) VALUES(1,'991000000001','A','2026-01-01')")
        db.commit()
        storage.migrate(db)
        storage.migrate(db)  # a second run changes nothing
        plan = db.execute('SELECT * FROM plans').fetchone()
        self.assertEqual((plan['salary_kobo'], plan['savings_kobo'], plan['destination_bps']), (60_000_010, 20_000_007, 1250))
        self.assertEqual(json.loads(plan['beneficiaries_json'])[0]['amount_kobo'], 100_029)
        tx = db.execute('SELECT * FROM transactions').fetchone()
        self.assertEqual((tx['status'], tx['total_allocated_kobo'], tx['remaining_kobo']), ('Simulated', 27_600_010, 32_400_000))
        self.assertEqual(db.execute('SELECT status FROM kyc_profiles').fetchone()[0], 'Not started')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM collection_accounts').fetchone()[0], 0)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)
        self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        db.close()


class IndependentRulesAndTransferTests(Base):
    def test_saved_beneficiary_rule_and_provider_settlement(self):
        user=self.sign_up()
        self.verify_identity()
        r=self.client.post('/api/beneficiaries',json={'name':'Jane','category':'family','bank_code':'001','bank_name':'Test Bank','account_number':'1234567890'})
        self.assertEqual(r.status_code,201,body(r)); beneficiary=body(r)
        self.assertEqual(beneficiary['account_last4'],'7890')
        self.assertNotIn('account_number',beneficiary)
        r=self.client.post('/api/rules',json={'destination_type':'beneficiary','destination_id':beneficiary['id'],'method':'fixed','amount':2,'priority':1})
        self.assertEqual(r.status_code,201,body(r)); rule=body(r)
        self.assertEqual(self.client.post(f"/api/rules/{rule['id']}/activate").status_code,200)
        self.assertEqual(self.simulate_salary(user['email'],1000,'rule-transfer').status_code,201)
        r=self.client.post('/api/plans',json={'name':'Salary','salary':1000,'savings':0,'destination_percentage':0})
        self.assertEqual(r.status_code,201,body(r)); pid=body(r)['id']
        preview=body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertTrue(preview['can_run'])
        self.assertEqual(preview['split']['total_allocated'],2.0)
        self.assertEqual(self.client.put(f"/api/rules/{rule['id']}",json={'method':'fixed','amount':3}).status_code,200)
        stale=self.client.post(f'/api/plans/{pid}/execute',json={'plan_version':preview['plan']['plan_version'],'payin_id':preview['payin']['id']})
        self.assertEqual(stale.status_code,409)
        preview=body(self.client.get(f'/api/plans/{pid}/preview'))
        self.assertEqual(preview['split']['total_allocated'],3.0)
        r=self.client.post(f'/api/plans/{pid}/execute',json={'plan_version':preview['plan']['plan_version'],'payin_id':preview['payin']['id']})
        self.assertEqual(r.status_code,200,body(r)); self.assertEqual(body(r)['transaction']['status'],'Pending')
        with patch.dict(os.environ,{'PAYSplit_TRANSFER_SWEEP_SECRET':'x'*32}):
            r=self.client.post('/api/internal/paystack/transfer-sweep',headers={'Authorization':'Bearer '+'x'*32})
        self.assertEqual(r.status_code,200,body(r)); self.assertEqual(body(r)['results'][0]['status'],'retrying')
        self.assertEqual(len(self.payments.transfer_calls),1)
        with patch.dict(os.environ,{'PAYSplit_TRANSFER_SWEEP_SECRET':'x'*32}):
            r=self.client.post('/api/internal/paystack/transfer-sweep',headers={'Authorization':'Bearer '+'x'*32})
        self.assertEqual(body(r)['results'][0]['status'],'retrying')
        self.assertEqual(len(self.payments.transfer_calls),1)
        self.payments.lookup_result={'found':True,'status':'success','transfer_code':'TRF_test'}
        with patch.dict(os.environ,{'PAYSplit_TRANSFER_SWEEP_SECRET':'x'*32}):
            r=self.client.post('/api/internal/paystack/transfer-sweep',headers={'Authorization':'Bearer '+'x'*32})
        self.assertEqual(body(r)['results'][0]['status'],'success')
        self.assertEqual(len(self.payments.transfer_calls),1)
        with get_db() as db: self.assertEqual(ledger.trial_balance(db),0)
        self.assertEqual(body(self.client.get('/api/transfers'))[0]['status'],'success')


if __name__ == '__main__':
    unittest.main()


class ScreenTextTests(unittest.TestCase):
    """Checks on the browser files for the Step 1 fixes that have no server side."""
    root = Path(__file__).resolve().parent

    def read(self, name):
        return (self.root / name).read_text(encoding='utf-8')

    def test_password_form_does_not_use_the_event_after_waiting(self):
        js = self.read('static/settings.js')
        self.assertNotIn('e.currentTarget.reset()', js)
        self.assertIn('const form=e.currentTarget', js)

    def test_admin_sign_in_signs_out_a_non_admin(self):
        html = self.read('templates/admin_login.html')
        self.assertIn("fetch('/api/auth/logout'", html)

    def test_admin_pages_send_signed_out_admins_to_the_admin_sign_in(self):
        js = self.read('static/admin.js')
        self.assertIn("location.href='/admin/login'", js)
        self.assertNotIn('SIMULATED', js.upper().replace('SIMULATION', ''))
        self.assertNotIn('Not available', js)

    def test_settings_email_text_is_current(self):
        self.assertNotIn('preview', self.read('templates/settings.html'))
