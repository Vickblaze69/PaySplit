import os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from typing import Any, cast

os.environ['PAYSplit_DB']=os.path.join(tempfile.gettempdir(),'paysplit_test.db')
os.environ['PAYSplit_REQUIRE_AUTH']='0'  # Demo fallback is permitted only by explicit test opt-in.
os.environ['PAYSplit_SEED_DEMO']='1'
try: os.remove(os.environ['PAYSplit_DB'])
except FileNotFoundError: pass
import app as app_module
from app import app, get_db, init_db
from money import percentage_amount_cents

def body(response)->Any: return cast(Any,response.get_json() or {})

class PaySplitApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): init_db()
    def setUp(self): self.client=app.test_client()
    def payload(self): return {'name':'Test flow','salary':600000,'destination_name':'Everyday account','destination_percentage':15,'savings':200000,'frequency':'Monthly','beneficiaries':[{'name':'Mum','amount':100000},{'name':'Brother','amount':50000}]}
    def test_create_plan_calculates_remaining_balance(self):
        r=self.client.post('/api/plans',json=self.payload()); self.assertEqual(r.status_code,201); self.assertEqual(body(r)['total_allocated'],440000); self.assertEqual(body(r)['remaining_balance'],160000)
    def test_rejects_over_budget_plan(self):
        p=self.payload(); p['savings']=500000; r=self.client.post('/api/plans',json=p); self.assertEqual(r.status_code,400); self.assertIn('exceed',body(r)['error'])
    def test_execution_persists_transaction_and_balanced_ledger(self):
        pid=body(self.client.post('/api/plans',json=self.payload()))['id']; preview=body(self.client.get(f'/api/plans/{pid}/preview')); run=self.client.post(f'/api/plans/{pid}/execute',json={'cycle_key':preview['cycle_key'],'plan_version':preview['plan']['plan_version']}); self.assertEqual(run.status_code,200); tx=self.client.get('/api/transactions'); self.assertTrue(any(t['id']==body(run)['id'] for t in body(tx))); ledger=self.client.get(f"/api/transactions/{body(run)['id']}/ledger"); self.assertEqual(ledger.status_code,200); self.assertTrue(body(ledger)['balanced']); self.assertEqual(body(ledger)['debit_total_kobo'],body(ledger)['credit_total_kobo']); self.assertEqual(self.client.get(f"/api/receipts/{body(run)['id']}").status_code,200); self.assertEqual(body(run)['status'],'Simulated')
    def test_rejects_malformed_request_body(self):
        r=self.client.post('/api/plans',json=['not','an','object']); self.assertEqual(r.status_code,400); self.assertIn('JSON object',body(r)['error'])
    def test_rejects_non_finite_salary(self):
        p=self.payload(); p['salary']='NaN'; r=self.client.post('/api/plans',json=p); self.assertEqual(r.status_code,400); self.assertIn('finite',body(r)['error'])
    def test_rejects_non_object_beneficiary(self):
        p=self.payload(); p['beneficiaries']=['not an object']; r=self.client.post('/api/plans',json=p); self.assertEqual(r.status_code,400); self.assertIn('beneficiary',body(r)['error'].lower())
    def test_execution_is_idempotent_per_cycle(self):
        pid=body(self.client.post('/api/plans',json=self.payload()))['id']; preview=body(self.client.get(f'/api/plans/{pid}/preview')); p={'plan_version':preview['plan']['plan_version'],'cycle_key':preview['cycle_key']}; self.assertEqual(self.client.post(f'/api/plans/{pid}/execute',json=p).status_code,200); self.assertEqual(self.client.post(f'/api/plans/{pid}/execute',json=p).status_code,409)
    def test_execution_requires_preview_version_and_current_cycle(self):
        pid=body(self.client.post('/api/plans',json=self.payload()))['id']; preview=body(self.client.get(f'/api/plans/{pid}/preview')); self.assertEqual(self.client.post(f'/api/plans/{pid}/execute',json={}).status_code,400); p={'plan_version':preview['plan']['plan_version'],'cycle_key':'tampered-cycle'}; self.assertEqual(self.client.post(f'/api/plans/{pid}/execute',json=p).status_code,409)
    def test_execution_rejects_stale_preview_version(self):
        pid=body(self.client.post('/api/plans',json=self.payload()))['id']; preview=body(self.client.get(f'/api/plans/{pid}/preview')); p=self.payload(); p['savings']=200000.01; self.client.put(f'/api/plans/{pid}',json=p); r=self.client.post(f'/api/plans/{pid}/execute',json={'plan_version':preview['plan']['plan_version'],'cycle_key':preview['cycle_key']}); self.assertEqual(r.status_code,409); self.assertIn('changed after preview',body(r)['error'])
    def test_percentage_allocation_rounds_down_at_half_kobo(self):
        self.assertEqual(percentage_amount_cents(1,5000),0); self.assertEqual(percentage_amount_cents(3,5000),1)
    def test_private_endpoints_deny_anonymous_access_when_auth_required(self):
        client=app.test_client()
        with patch.dict(os.environ,{'PAYSplit_REQUIRE_AUTH':'1'}): self.assertEqual(client.get('/api/plans').status_code,401)
    def test_landing_auth_routes_render_the_pdf_auth_screens(self):
        login=self.client.get('/login'); signup=self.client.get('/get-started')
        self.assertEqual(login.status_code,200); self.assertIn(b'auth-flow.css',login.data); self.assertIn(b'Welcome back!',login.data)
        self.assertEqual(signup.status_code,200); self.assertIn(b'Create an account',signup.data); self.assertIn(b'auth-register-phone',signup.data); self.assertIn(b'6-digit code',signup.data)
    def test_login_remember_option_controls_permanent_session(self):
        email='remember-session@example.com'
        self.assertEqual(self.client.post('/api/auth/register',json={'email':email,'name':'Remember User','phone':'+234 800 000 0000','password':'strong-password'}).status_code,201)
        self.assertEqual(body(self.client.get('/api/auth/me'))['user']['phone'],'+234 800 000 0000')
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login',json={'email':email,'password':'strong-password','remember':True}).status_code,200)
        with self.client.session_transaction() as sess: self.assertTrue(sess.permanent)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.post('/api/auth/login',json={'email':email,'password':'strong-password'}).status_code,200)
        with self.client.session_transaction() as sess: self.assertFalse(sess.permanent)
    def test_fresh_database_has_no_seeded_demo_user_by_default(self):
        path=Path(tempfile.mkdtemp())/'fresh.db'
        with patch.object(app_module,'DB_PATH',path),patch.dict(os.environ,{'PAYSplit_SEED_DEMO':'0'}):
            app_module.init_db()
            with app_module.get_db() as db:self.assertIsNone(db.execute('SELECT id FROM users WHERE email=?',('demo@paysplit.local',)).fetchone())
    def test_admin_user_views_are_role_gated_and_scoped(self):
        user=self.client.post('/api/auth/register',json={'email':'admin-target@example.com','name':'Target User','password':'strong-password'}).get_json()['user']; self.assertEqual(self.client.get('/api/admin/users').status_code,403)
        with get_db() as db: db.execute("UPDATE users SET role='admin' WHERE email='admin-target@example.com'")
        rows=self.client.get('/api/admin/users?q=Target').get_json(); self.assertEqual(len(rows),1); detail=self.client.get(f"/api/admin/users/{user['id']}"); self.assertEqual(detail.status_code,200); self.assertEqual(body(detail)['user']['email'],'admin-target@example.com'); self.assertEqual(self.client.get('/admin/users').status_code,200)

class PaySplitOwnershipAndWorkflowTests(unittest.TestCase):
    def setUp(self): self.client=app.test_client()
    def register(self,email,name):
        r=self.client.post('/api/auth/register',json={'email':email,'name':name,'password':'strong-password'}); self.assertEqual(r.status_code,201); return body(r)['user']
    def plan_payload(self): return {'name':'Owned plan','salary':100000,'destination_name':'Bills','destination_percentage':10,'savings':20000,'frequency':'Monthly','beneficiaries':[{'name':'Mum','amount':10000}]}
    def test_users_cannot_read_or_edit_each_others_plans(self):
        self.register('owner-a@example.com','Owner A'); pid=body(self.client.post('/api/plans',json=self.plan_payload()))['id']; self.client.post('/api/auth/logout'); self.register('owner-b@example.com','Owner B'); self.assertEqual(self.client.get('/api/plans').get_json(),[]); self.assertEqual(self.client.get(f'/api/plans/{pid}/preview').status_code,404); self.assertEqual(self.client.put(f'/api/plans/{pid}',json=self.plan_payload()).status_code,404)
    def test_profile_and_password_settings_persist(self):
        self.register('settings@example.com','Settings User'); r=self.client.put('/api/auth/profile',json={'name':'Updated Name','phone':'+234 800 000 0000'}); self.assertEqual(r.status_code,200); user=body(self.client.get('/api/auth/me'))['user']; self.assertEqual(user['name'],'Updated Name'); self.assertEqual(user['phone'],'+234 800 000 0000'); self.assertEqual(self.client.post('/api/auth/password',json={'current_password':'wrong-password','new_password':'stronger-password'}).status_code,401); self.assertEqual(self.client.post('/api/auth/password',json={'current_password':'strong-password','new_password':'stronger-password'}).status_code,200); self.client.post('/api/auth/logout'); self.assertEqual(self.client.post('/api/auth/login',json={'email':'settings@example.com','password':'stronger-password'}).status_code,200)
    def test_workflow_endpoints_are_owned_and_payins_are_idempotent(self):
        user=self.register('workflow@example.com','Workflow User'); self.assertEqual(self.client.post('/api/kyc/start').status_code,200); account=self.client.get('/api/collection-account'); self.assertEqual(account.status_code,200); self.assertTrue(body(account)['account_number']); self.assertEqual(self.client.post('/api/wallets',json={'category':'Emergency','target':50000}).status_code,201); payin={'event_id':'evt-workflow-1','email':user['email'],'amount':250000,'reference':'salary-1'}; self.assertEqual(self.client.post('/api/payins/webhook',json=payin).status_code,503)
        with patch.dict(os.environ,{'PAYSplit_ALLOW_SIMULATION_WEBHOOK':'1'}):
            self.assertEqual(self.client.post('/api/payins/webhook',json=payin).status_code,201); duplicate=self.client.post('/api/payins/webhook',json=payin); self.assertEqual(duplicate.status_code,200); self.assertTrue(body(duplicate)['duplicate'])
        self.assertGreaterEqual(len(body(self.client.get('/api/notifications'))),2); self.assertEqual(self.client.get('/api/statements').status_code,200)

if __name__=='__main__': unittest.main()
