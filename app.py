from __future__ import annotations
import json, os, secrets, sqlite3, urllib.request, urllib.error
import hmac
import hashlib
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from flask import Flask, jsonify, redirect, render_template, request, session, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash
from money import from_cents, percentage_amount_cents, percentage_to_basis_points, to_cents

BASE_DIR=Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / '.env')
except ImportError:
    pass
DATA_DIR=BASE_DIR/'data'
DB_PATH=Path(os.environ.get('PAYSplit_DB', DATA_DIR/'paysplit.db'))
app=Flask(__name__)
app.secret_key=os.environ.get('PAYSplit_SECRET_KEY') or secrets.token_urlsafe(48)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',SESSION_COOKIE_SECURE=os.environ.get('PAYSplit_COOKIE_SECURE','0')=='1',PERMANENT_SESSION_LIFETIME=timedelta(days=30))

def supabase_config():
    url=os.environ.get('SUPABASE_URL','').strip().rstrip('/')
    key=os.environ.get('SUPABASE_PUBLISHABLE_KEY','').strip()
    return (url,key) if url and key else (None,None)

def supabase_request(path, payload=None, *, access_token=None, method='POST'):
    base,key=supabase_config()
    if not base or not key: raise RuntimeError('Supabase is not configured. Add SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY to your environment.')
    headers={'apikey':key,'Content-Type':'application/json'}
    if access_token: headers['Authorization']=f'Bearer {access_token}'
    data=json.dumps(payload or {}).encode() if payload is not None else None
    req=urllib.request.Request(base+'/auth/v1/'+path,data=data,headers=headers,method=method)
    try:
        with urllib.request.urlopen(req,timeout=20) as response:
            raw=response.read().decode(); return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try: detail=json.loads(exc.read().decode())
        except Exception: detail={}
        message=detail.get('msg') or detail.get('message') or detail.get('error_description') or detail.get('error') or 'Supabase authentication request failed.'
        raise ValueError(message)

def paystack_request(path, payload=None, method='POST'):
    secret_key = os.environ.get('PAYSTACK_SECRET_KEY', '').strip()

    if not secret_key:
        raise RuntimeError('Paystack secret key is not configured.')

    headers = {
        'Authorization': f'Bearer {secret_key}',
        'Content-Type': 'application/json'
    }

    data = json.dumps(payload).encode() if payload is not None else None

    req = urllib.request.Request(
        'https://api.paystack.co' + path,
        data=data,
        headers=headers,
        method=method
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode())

    except urllib.error.HTTPError as exc:
        try:
            result = json.loads(exc.read().decode())
            message = result.get('message', 'Paystack request failed.')
        except Exception:
            message = 'Paystack request failed.'

        raise ValueError(message)

    except urllib.error.URLError:
        raise RuntimeError('Could not connect to Paystack. Please try again.')

def paystack_request(path, payload=None, method='GET'):
    secret = os.environ.get('PAYSTACK_SECRET_KEY', '').strip()

    if not secret:
        raise RuntimeError('Paystack secret key is not configured.')

    if not secret.startswith('sk_test_'):
        raise RuntimeError('PaySplit is currently restricted to Paystack Test Mode.')

    headers = {
    'Authorization': f'Bearer {secret}',
    'Content-Type': 'application/json',
    'User-Agent': 'PaySplit/1.0 (Python Payment Integration)'
}

    data = json.dumps(payload).encode() if payload is not None else None

    req = urllib.request.Request(
        f'https://api.paystack.co/{path.lstrip("/")}',
        data=data,
        headers=headers,
        method=method,
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read().decode())

        if not result.get('status'):
            raise ValueError(result.get('message', 'Paystack request failed.'))

        return result.get('data', {})

    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            detail = json.loads(raw)
            message = detail.get("message") or raw
        except Exception:
            message = raw or str(exc)
        raise ValueError(f"Paystack HTTP {exc.code}: {message[:500]}")

def now_iso(): return datetime.now(timezone.utc).isoformat()
def get_db():
    DATA_DIR.mkdir(parents=True,exist_ok=True); db=sqlite3.connect(DB_PATH); db.row_factory=sqlite3.Row; db.execute('PRAGMA foreign_keys=ON'); return db

def init_db():
    with get_db() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,name TEXT NOT NULL,password_hash TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'user',email_verified INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,phone TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL DEFAULT 1,name TEXT NOT NULL,salary REAL NOT NULL,destination_name TEXT NOT NULL,destination_percentage REAL NOT NULL DEFAULT 0,savings REAL NOT NULL DEFAULT 0,frequency TEXT NOT NULL DEFAULT 'Monthly',beneficiaries_json TEXT NOT NULL DEFAULT '[]',created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS transactions(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL DEFAULT 1,plan_id INTEGER,cycle_key TEXT,plan_name TEXT NOT NULL,salary REAL NOT NULL,total_allocated REAL NOT NULL,remaining_balance REAL NOT NULL,breakdown_json TEXT NOT NULL,status TEXT NOT NULL,executed_at TEXT NOT NULL,payin_id INTEGER,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE SET NULL);
        CREATE TABLE IF NOT EXISTS ledger_entries(id INTEGER PRIMARY KEY AUTOINCREMENT,transaction_id INTEGER NOT NULL,user_id INTEGER NOT NULL DEFAULT 1,plan_id INTEGER,account_kind TEXT NOT NULL,account_ref TEXT NOT NULL,direction TEXT NOT NULL CHECK(direction IN ('debit','credit')),amount_kobo INTEGER NOT NULL CHECK(amount_kobo>0),entry_type TEXT NOT NULL,metadata_json TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL,FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS kyc_profiles(user_id INTEGER PRIMARY KEY,status TEXT NOT NULL DEFAULT 'Not started',provider TEXT,reference TEXT,updated_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS collection_accounts(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL UNIQUE,provider TEXT NOT NULL DEFAULT 'simulation',account_number TEXT NOT NULL UNIQUE,account_name TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'Active',created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS payins(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,provider_event_id TEXT NOT NULL UNIQUE,amount REAL NOT NULL,status TEXT NOT NULL,reference TEXT NOT NULL,received_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS wallets(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,name TEXT NOT NULL,category TEXT NOT NULL,target REAL,balance REAL NOT NULL DEFAULT 0,created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,destination_type TEXT NOT NULL,destination_id INTEGER NOT NULL,mode TEXT NOT NULL CHECK(mode IN ('fixed','percentage')),value REAL NOT NULL,priority INTEGER NOT NULL DEFAULT 100,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,kind TEXT NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,read_at TEXT,created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS setup_checklist(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,item_key TEXT NOT NULL,completed INTEGER NOT NULL DEFAULT 0,completed_at TEXT,UNIQUE(user_id,item_key),FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS receipts(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,transaction_id INTEGER NOT NULL UNIQUE,receipt_number TEXT NOT NULL UNIQUE,created_at TEXT NOT NULL,FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT);
        DROP INDEX IF EXISTS idx_transactions_user_cycle;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_transactions_plan_cycle ON transactions(plan_id,cycle_key) WHERE cycle_key IS NOT NULL AND plan_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_ledger_transaction ON ledger_entries(transaction_id,id);
        CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id,created_at DESC);
        ''')
        for table in ('plans','transactions','ledger_entries'):
            cols={r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
            if 'user_id' not in cols: db.execute(f'ALTER TABLE {table} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1')
                    # PaySplit admin test-pay-in support
        payin_cols = {
            r['name'] for r in db.execute('PRAGMA table_info(payins)')
        }

        if 'plan_id' not in payin_cols:
            db.execute(
                'ALTER TABLE payins ADD COLUMN plan_id INTEGER'
            )

        if 'source' not in payin_cols:
            db.execute(
                "ALTER TABLE payins ADD COLUMN source TEXT NOT NULL DEFAULT 'user'"
            )

        # Prevent one confirmed pay-in from generating multiple splits.
        db.execute('''
            CREATE UNIQUE INDEX IF NOT EXISTS idx_transactions_payin
            ON transactions(payin_id)
            WHERE payin_id IS NOT NULL
        ''')
        user_cols={r['name'] for r in db.execute('PRAGMA table_info(users)')}
        if 'phone' not in user_cols: db.execute("ALTER TABLE users ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
        demo=db.execute('SELECT id FROM users WHERE email=?',('demo@paysplit.local',)).fetchone()
        if not demo and os.environ.get('PAYSplit_SEED_DEMO','0')=='1':
            demo_id=db.execute('INSERT INTO users(email,name,password_hash,role,email_verified,created_at) VALUES(?,?,?,?,?,?)',('demo@paysplit.local','Annah Sunday',generate_password_hash('demo-password'),'user',1,now_iso())).lastrowid
        else: demo_id=demo['id'] if demo else None
        if demo_id:
            for table in ('plans','transactions','ledger_entries'): db.execute(f'UPDATE {table} SET user_id=? WHERE user_id IS NULL OR user_id=0',(demo_id,))
        # Historical successful/completed records in this app were simulations, not external transfers.
        db.execute("UPDATE transactions SET status='Simulated' WHERE status IN ('Successful','Completed')")
        checklist_keys=('account','email','kyc','collection_account','plan','first_preview')
        for user_row in db.execute('SELECT id FROM users').fetchall():
            for item_key in checklist_keys:
                db.execute('INSERT OR IGNORE INTO setup_checklist(user_id,item_key) VALUES(?,?)',(user_row['id'],item_key))

def err(message,status=400): return jsonify({'error':message}),status
def current_user(db):
    row=db.execute('SELECT * FROM users WHERE id=?',(session.get('user_id'),)).fetchone() if session.get('user_id') else None
    if row and not row['email_verified']:
        session.clear(); row=None
    if not row and os.environ.get('PAYSplit_REQUIRE_AUTH','1')=='0':
        row=db.execute('SELECT * FROM users WHERE email=?',('demo@paysplit.local',)).fetchone()
        if row: session['user_id']=row['id']
    return row
def notify(db,uid,kind,title,body): db.execute('INSERT INTO notifications(user_id,kind,title,body,created_at) VALUES(?,?,?,?,?)',(uid,kind,title,body,now_iso()))
CHECKLIST_ITEMS=(
    ('account','Create your account','Your PaySplit workspace is ready.','complete'),
    ('email','Verify your email','Confirm your email so we can keep your account secure.','preview'),
    ('kyc','Review identity verification','Identity verification is available as a preview step until a provider is connected.','preview'),
    ('collection_account','Set up a collection account','Preview where your salary would be received.','preview'),
    ('plan','Create your first salary plan','Choose how your salary should be allocated.','plan'),
    ('first_preview','Preview your first split','Review the allocation before anything is run.','preview'),
)
def ensure_checklist(db,uid):
    for item_key,_,_,_ in CHECKLIST_ITEMS: db.execute('INSERT OR IGNORE INTO setup_checklist(user_id,item_key) VALUES(?,?)',(uid,item_key))
def checklist_payload(db,u):
    ensure_checklist(db,u['id'])
    plan=db.execute('SELECT id FROM plans WHERE user_id=? LIMIT 1',(u['id'],)).fetchone()
    kyc=db.execute("SELECT status FROM kyc_profiles WHERE user_id=?",(u['id'],)).fetchone()
    collection=db.execute('SELECT id FROM collection_accounts WHERE user_id=?',(u['id'],)).fetchone()
    preview=db.execute('SELECT id FROM transactions WHERE user_id=? LIMIT 1',(u['id'],)).fetchone()
    dynamic={'account':True,'email':bool(u['email_verified']),'kyc':bool(kyc and kyc['status']=='Approved'),'collection_account':bool(collection),'plan':bool(plan),'first_preview':bool(preview)}
    out=[]
    for item_key,title,description,kind in CHECKLIST_ITEMS:
        row=db.execute('SELECT completed,completed_at FROM setup_checklist WHERE user_id=? AND item_key=?',(u['id'],item_key)).fetchone()
        complete=dynamic[item_key] or bool(row and row['completed'])
        out.append({'id':item_key,'title':title,'description':description,'kind':kind,'status':'complete' if complete else 'pending','completed_at':row['completed_at'] if row else None})
    completed=sum(x['status']=='complete' for x in out)
    return {'items':out,'completed':completed,'total':len(out),'percent':round(completed/len(out)*100)}
def cycle_key_for(frequency):
    d=datetime.now(timezone.utc)
    if frequency=='Weekly': y,w,_=d.isocalendar(); return f'{y}-W{w:02d}'
    if frequency=='Biweekly': y,w,_=d.isocalendar(); return f'{y}-BW{((w-1)//2)+1:02d}'
    return d.strftime('%Y-%m')

def build_breakdown(p:dict[str,Any]):
    salary=to_cents(p.get('salary'),'Salary',allow_zero=False); pct=percentage_to_basis_points(p.get('destination_percentage',0),'Destination percentage'); savings=to_cents(p.get('savings',0),'Savings'); dest=str(p.get('destination_name') or 'Everyday account').strip() or 'Everyday account'
    if len(dest)>80: raise ValueError('Destination names must be 80 characters or fewer')
    people=p.get('beneficiaries') or []
    if not isinstance(people,list): raise ValueError('Beneficiaries must be a list')
    if len(people)>25: raise ValueError('A plan can have at most 25 beneficiaries')
    clean=[]
    for x in people:
        if not isinstance(x,dict): raise ValueError('Each beneficiary must be an object')
        name=str(x.get('name','')).strip()
        if not name: raise ValueError('Every beneficiary needs a name')
        amount=to_cents(x.get('amount'),f'Amount for {name}')
        bank_name=str(x.get('bank_name') or 'PaySplit Demo Bank').strip()[:60]
        account_number=str(x.get('account_number') or '').strip().replace(' ','').replace('-','')
        if account_number and (len(account_number)!=10 or not account_number.isascii() or not account_number.isdigit()): raise ValueError(f'Account number for {name} must be 10 digits')
        clean.append({'name':name,'amount':from_cents(amount),'amount_cents':amount,'bank_name':bank_name,'account_number':account_number})
    dest_amount=percentage_amount_cents(salary,pct); people_total=sum(x['amount_cents'] for x in clean); total=dest_amount+people_total+savings
    if total>salary: raise ValueError(f'Allocations exceed salary by ₦{from_cents(total-salary):,.2f}')
    items=[{'label':'Savings','amount':from_cents(savings),'kind':'savings','color':'#b7f36b'},{'label':dest,'amount':from_cents(dest_amount),'kind':'destination','color':'#8b7cff'}]
    items += [{'label':x['name'],'amount':x['amount'],'kind':'beneficiary','color':'#f7b955'} for x in clean]
    return {'salary':from_cents(salary),'destination_name':dest,'destination_percentage':from_cents(pct),'destination_amount':from_cents(dest_amount),'savings':from_cents(savings),'beneficiaries':[{'name':x['name'],'amount':x['amount'],'bank_name':x['bank_name'],'account_number':x['account_number']} for x in clean],'beneficiary_total':from_cents(people_total),'total_allocated':from_cents(total),'remaining_balance':from_cents(salary-total),'allocation_percent':round(total/salary*100,1),'items':items}

def plan_dict(r):
    p={'salary':r['salary'],'destination_name':r['destination_name'],'destination_percentage':r['destination_percentage'],'savings':r['savings'],'beneficiaries':json.loads(r['beneficiaries_json'])}; out={'id':r['id'],'name':r['name'],'frequency':r['frequency'],'created_at':r['created_at'],'updated_at':r['updated_at'],**build_breakdown(p)}
    fields={k:out[k] for k in ('id','name','frequency','salary','destination_name','destination_percentage','savings','beneficiaries','updated_at')}; out['plan_version']=sha256(json.dumps(fields,sort_keys=True,separators=(',',':')).encode()).hexdigest(); return out

def owned_plan(db,pid,uid): return db.execute('SELECT * FROM plans WHERE id=? AND user_id=?',(pid,uid)).fetchone()
@app.after_request
def headers(r):
    r.headers.setdefault('X-Content-Type-Options','nosniff'); r.headers.setdefault('Referrer-Policy','strict-origin-when-cross-origin'); r.headers.setdefault('Permissions-Policy','camera=(), microphone=(), geolocation=()'); return r
@app.get('/')
def index(): return render_template('landing.html')

@app.get('/dashboard')
@app.get('/history')
def dashboard():
    with get_db() as db:
        if not current_user(db): return redirect('/login')
    return render_template('dashboard.html')
@app.get('/auth/reset-password')
def auth_reset_password():
    return render_template('landing.html', auth_intent='reset_password')
@app.get('/login')
def login_page(): return render_template('landing.html',auth_intent='login')
@app.get('/get-started')
def signup_page(): return render_template('landing.html',auth_intent='register')
@app.get('/settings')
def settings():
    with get_db() as db:
        if not current_user(db): return redirect('/login')
    return render_template('settings.html')
@app.get('/admin/login')
def admin_login_page():
    with get_db() as db:
        u=current_user(db)
        if u and u['role']=='admin': return redirect('/admin')
    return render_template('admin_login.html')

@app.get('/admin')
@app.get('/admin/users')
@app.get('/admin/users/<int:user_id>')
def admin_users_page(user_id=None):
    with get_db() as db:
        u=current_user(db)
        if not u or u['role']!='admin':return redirect('/admin/login')
        return render_template('admin.html',target_user_id=user_id)
@app.get('/health')
def health(): return jsonify({'ok':True,'service':'paysplit'})
@app.get('/manus-routes.json')
def routes(): return send_from_directory(BASE_DIR/'public','manus-routes.json',mimetype='application/json')

@app.post('/api/auth/register')
def register():
    p=request.get_json(silent=True) or {}; email=str(p.get('email','')).strip().lower(); name=str(p.get('name','')).strip(); phone=str(p.get('phone','')).strip(); password=str(p.get('password',''))
    if not email or '@' not in email: return err('Enter a valid email')
    if len(password)<8: return err('Password must be at least 8 characters')
    if not name: return err('Name is required')
    if len(phone)>40: return err('Phone number must be 40 characters or fewer')
    if not supabase_config()[0]: return err('Supabase is not configured on the server. Add the project URL and publishable key.',503)
    with get_db() as db:
        existing=db.execute('SELECT id FROM users WHERE email=?',(email,)).fetchone()
        if existing: return err('An account with that email already exists. Please sign in.',409)
    try:
        result=supabase_request('signup',{'email':email,'password':password,'data':{'name':name,'phone':phone}})
    except (ValueError,RuntimeError) as exc: return err(str(exc),400 if isinstance(exc,ValueError) else 503)
    supa_user=result.get('user') or result
    if not supa_user.get('id'): return err('Supabase did not return an account. Please try again.',502)
    with get_db() as db:
        try:
            uid=db.execute('INSERT INTO users(email,name,password_hash,phone,created_at,email_verified) VALUES(?,?,?,?,?,0)',(email,name,generate_password_hash(secrets.token_urlsafe(32)),phone,now_iso())).lastrowid
        except sqlite3.IntegrityError: return err('An account with that email already exists. Please sign in.',409)
        db.execute('INSERT INTO kyc_profiles(user_id,updated_at) VALUES(?,?)',(uid,now_iso()))
    session.clear(); session['pending_email']=email; session['pending_name']=name
    return jsonify({'user':{'id':uid,'email':email,'name':name,'role':'user','email_verified':False},'verification_required':True}),201

@app.post('/api/auth/verify')
def verify_email():
    p=request.get_json(silent=True) or {}; email=str(p.get('email') or session.get('pending_email') or '').strip().lower(); token=str(p.get('token') or '').strip()
    if not email or not token or not token.isdigit(): return err('Enter the verification code sent to your email.')
    try: result=supabase_request('verify',{'type':'signup','email':email,'token':token})
    except (ValueError,RuntimeError) as exc: return err(str(exc),400 if isinstance(exc,ValueError) else 503)
    supa_user=result.get('user') or {}; access=result.get('access_token')
    if not supa_user.get('id') or not access: return err('Email verification did not return a valid session. Request a new code and try again.',401)
    with get_db() as db:
        u=db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if not u: return err('Your PaySplit profile was not found. Please register again.',404)
        db.execute('UPDATE users SET email_verified=1 WHERE id=?',(u['id'],))
        session.clear(); session['user_id']=u['id']; session['supabase_access_token']=access; session.permanent=True
        return jsonify({'ok':True,'user':{'id':u['id'],'email':email,'name':u['name'],'role':u['role'],'email_verified':True}})

@app.post('/api/auth/resend')
def resend_verification():
    p=request.get_json(silent=True) or {}; email=str(p.get('email') or session.get('pending_email') or '').strip().lower()
    if not email: return err('Enter your email address first.')
    try: supabase_request('resend',{'type':'signup','email':email})
    except (ValueError,RuntimeError) as exc: return err(str(exc),400 if isinstance(exc,ValueError) else 503)
    return jsonify({'ok':True,'message':'A new verification code has been requested. Check your inbox and spam folder.'})

@app.post('/api/auth/login')
def login():
    p=request.get_json(silent=True) or {}; email=str(p.get('email','')).strip().lower(); password=str(p.get('password',''))
    if not supabase_config()[0]: return err('Supabase is not configured on the server.',503)
    try: result=supabase_request('token?grant_type=password',{'email':email,'password':password})
    except (ValueError,RuntimeError) as exc: return err(str(exc),401 if isinstance(exc,ValueError) else 503)
    supa_user=result.get('user') or {}; confirmed=bool(supa_user.get('email_confirmed_at') or supa_user.get('confirmed_at'))
    if not confirmed: return err('Please verify your email before signing in. Check your inbox for the verification code.',403)
    with get_db() as db:
        u=db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if not u:
            metadata=supa_user.get('user_metadata') or {}; name=str(metadata.get('name') or email.split('@')[0]); phone=str(metadata.get('phone') or '')
            uid=db.execute('INSERT INTO users(email,name,password_hash,phone,created_at,email_verified) VALUES(?,?,?,?,?,1)',(email,name,generate_password_hash(secrets.token_urlsafe(32)),phone,now_iso())).lastrowid
            db.execute('INSERT INTO kyc_profiles(user_id,updated_at) VALUES(?,?)',(uid,now_iso())); u=db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        else: db.execute('UPDATE users SET email_verified=1 WHERE id=?',(u['id'],))
        session.clear(); session['user_id']=u['id']; session['supabase_access_token']=result.get('access_token'); session.permanent=bool(p.get('remember'))
        return jsonify({'user':{'id':u['id'],'email':u['email'],'name':u['name'],'role':u['role'],'email_verified':True}})

@app.post('/api/auth/password-reset')
def password_reset():
    p = request.get_json(silent=True) or {}
    email = str(p.get('email', '')).strip().lower()

    if not email or '@' not in email:
        return err('Enter the email address for your account.')

    redirect_url = request.host_url.rstrip('/') + '/auth/reset-password'
    query = urlencode({'redirect_to': redirect_url})

    try:
        supabase_request(
            f'recover?{query}',
            {'email': email}
        )
    except (ValueError, RuntimeError) as exc:
        return err(
            str(exc),
            400 if isinstance(exc, ValueError) else 503
        )

    return jsonify({
        'ok': True,
        'message': 'If an account exists for that email, Supabase will send password recovery instructions.'
    })


@app.post('/api/auth/password-recovery-session')
def password_recovery_session():
    p = request.get_json(silent=True) or {}
    token = str(p.get('access_token', '')).strip()

    if not token:
        return err('The recovery link is missing or invalid.', 401)

    try:
        user = supabase_request(
            'user',
            access_token=token,
            method='GET'
        )
    except (ValueError, RuntimeError):
        return err(
            'This password recovery link is invalid or expired. Request a new one.',
            401
        )

    if not user.get('id'):
        return err('Unable to verify the recovery session.', 401)

    session.clear()
    session['supabase_recovery_access_token'] = token

    return jsonify({'ok': True})

@app.post('/api/auth/password-recovery')
def complete_password_recovery():
    p = request.get_json(silent=True) or {}

    new_password = str(p.get('new_password', ''))
    token = session.get('supabase_recovery_access_token')

    if not token:
        return err(
            'Your recovery session has expired. Request a new password link.',
            401
        )

    if len(new_password) < 8:
        return err('Your new password must be at least 8 characters.')

    try:
        supabase_request(
            'user',
            {'password': new_password},
            access_token=token,
            method='PUT'
        )
    except (ValueError, RuntimeError) as exc:
        return err(
            str(exc),
            400 if isinstance(exc, ValueError) else 503
        )

    session.clear()

    return jsonify({
        'ok': True,
        'message': 'Your password has been updated successfully.'
    })
@app.post('/api/auth/logout')
def logout(): session.clear(); return jsonify({'ok':True})
@app.get('/api/auth/me')
def me():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        k=db.execute('SELECT * FROM kyc_profiles WHERE user_id=?',(u['id'],)).fetchone(); return jsonify({'user':{'id':u['id'],'email':u['email'],'name':u['name'],'phone':u['phone'],'role':u['role'],'email_verified':bool(u['email_verified'])},'kyc':dict(k) if k else None})

@app.put('/api/auth/profile')
def update_profile():
    p=request.get_json(silent=True)
    if not isinstance(p,dict):return err('Request body must be a JSON object')
    name=str(p.get('name','')).strip(); phone=str(p.get('phone','')).strip()
    if not name:return err('Name is required')
    if len(name)>120:return err('Name must be 120 characters or fewer')
    if len(phone)>40:return err('Phone number must be 40 characters or fewer')
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        db.execute('UPDATE users SET name=?,phone=? WHERE id=?',(name,phone,u['id']))
        return jsonify({'user':{'id':u['id'],'email':u['email'],'name':name,'phone':phone,'role':u['role'],'email_verified':bool(u['email_verified'])}})

@app.post('/api/auth/password')
def update_password():
    p=request.get_json(silent=True)
    if not isinstance(p,dict):return err('Request body must be a JSON object')
    old=str(p.get('current_password','')); new=str(p.get('new_password',''))
    if len(new)<8:return err('New password must be at least 8 characters')
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        token=session.get('supabase_access_token')
        if not token:return err('Please sign in again before changing your password.',401)
        try: supabase_request('user',{'password':new},access_token=token,method='PUT')
        except (ValueError,RuntimeError) as exc:return err(str(exc),400 if isinstance(exc,ValueError) else 503)
        notify(db,u['id'],'security','Password updated','Your account password was changed.')
        return jsonify({'ok':True})

@app.get('/api/setup-checklist')
def setup_checklist():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        return jsonify(checklist_payload(db,u))

@app.post('/api/setup-checklist/<item_key>/complete')
def complete_setup_item(item_key):
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        allowed={x[0] for x in CHECKLIST_ITEMS}
        if item_key not in allowed:return err('Checklist item not found',404)
        # Provider-dependent steps remain truthful: only mark account/setup acknowledgement here.
        if item_key in {'kyc','collection_account','email'}: return err('This step requires its provider workflow and cannot be completed manually',409)
        ensure_checklist(db,u['id']); db.execute('UPDATE setup_checklist SET completed=1,completed_at=? WHERE user_id=? AND item_key=?',(now_iso(),u['id'],item_key)); return jsonify(checklist_payload(db,u))

@app.get('/api/plans')
def plans():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        return jsonify([plan_dict(r) for r in db.execute('SELECT * FROM plans WHERE user_id=? ORDER BY updated_at DESC',(u['id'],)).fetchall()])
@app.post('/api/plans')
def create_plan():
    p=request.get_json(silent=True)
    if not isinstance(p,dict):return err('Request body must be a JSON object')
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        try:
            b=build_breakdown(p); name=str(p.get('name') or 'My salary plan').strip() or 'My salary plan'; freq=str(p.get('frequency') or 'Monthly')
            if freq not in {'Weekly','Biweekly','Monthly'}:raise ValueError('Choose a valid pay-cycle frequency')
        except ValueError as ex:return err(str(ex))
        ts=now_iso(); pid=db.execute('INSERT INTO plans(user_id,name,salary,destination_name,destination_percentage,savings,frequency,beneficiaries_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(u['id'],name,b['salary'],b['destination_name'],b['destination_percentage'],b['savings'],freq,json.dumps(b['beneficiaries']),ts,ts)).lastrowid; return jsonify(plan_dict(db.execute('SELECT * FROM plans WHERE id=?',(pid,)).fetchone())),201
@app.put('/api/plans/<int:pid>')
def update_plan(pid):
    p=request.get_json(silent=True)
    if not isinstance(p,dict):return err('Request body must be a JSON object')
    with get_db() as db:
        u=current_user(db); row=owned_plan(db,pid,u['id']) if u else None
        if not u:return err('Authentication required',401)
        if not row:return err('Plan not found',404)
        try:
            b=build_breakdown(p); name=str(p.get('name') or 'My salary plan').strip() or 'My salary plan'; freq=str(p.get('frequency') or 'Monthly')
            if freq not in {'Weekly','Biweekly','Monthly'}:raise ValueError('Choose a valid pay-cycle frequency')
        except ValueError as ex:return err(str(ex))
        db.execute('UPDATE plans SET name=?,salary=?,destination_name=?,destination_percentage=?,savings=?,frequency=?,beneficiaries_json=?,updated_at=? WHERE id=? AND user_id=?',(name,b['salary'],b['destination_name'],b['destination_percentage'],b['savings'],freq,json.dumps(b['beneficiaries']),now_iso(),pid,u['id'])); return jsonify(plan_dict(db.execute('SELECT * FROM plans WHERE id=?',(pid,)).fetchone()))
@app.get('/api/plans/<int:pid>/preview')
def preview(pid):
    with get_db() as db:
        u=current_user(db); row=owned_plan(db,pid,u['id']) if u else None
        if not u:return err('Authentication required',401)
        if not row:return err('Plan not found',404)
        p=plan_dict(row); return jsonify({'mode':'preview','plan':p,'cycle_key':cycle_key_for(p['frequency']),'previewed_at':now_iso()})
@app.post('/api/plans/<int:pid>/execute')
def execute(pid):
    p=request.get_json(silent=True)
    if not isinstance(p,dict):return err('Request body must be a JSON object')
    with get_db() as db:
        u=current_user(db); row=owned_plan(db,pid,u['id']) if u else None
        if not u:return err('Authentication required',401)
        if not row:return err('Plan not found',404)
        plan=plan_dict(row)
        if not p.get('plan_version') or not p.get('cycle_key'):return err('Preview this plan and submit its version and cycle key before simulating.',400)
        if p['plan_version']!=plan['plan_version']:return err('This plan changed after preview. Preview it again before executing.',409)
        cycle=cycle_key_for(plan['frequency'])
        if p['cycle_key']!=cycle:return err('The preview cycle has expired. Preview the current cycle again.',409)
        ts=now_iso()
        try: tid=db.execute('INSERT INTO transactions(user_id,plan_id,cycle_key,plan_name,salary,total_allocated,remaining_balance,breakdown_json,status,executed_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(u['id'],pid,cycle,plan['name'],plan['salary'],plan['total_allocated'],plan['remaining_balance'],json.dumps(plan['items']),'Simulated',ts)).lastrowid
        except sqlite3.IntegrityError:return err('This plan has already been executed for the current pay cycle',409)
        for item in plan['items']:
            amount=to_cents(item['amount'],f"Ledger amount for {item['label']}",allow_zero=True)
            if amount==0:continue
            meta=json.dumps({'label':item['label'],'kind':item['kind']},sort_keys=True)
            db.execute('INSERT INTO ledger_entries(transaction_id,user_id,plan_id,account_kind,account_ref,direction,amount_kobo,entry_type,metadata_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(tid,u['id'],pid,'salary_account','salary','debit',amount,'split_debit',meta,ts)); db.execute('INSERT INTO ledger_entries(transaction_id,user_id,plan_id,account_kind,account_ref,direction,amount_kobo,entry_type,metadata_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',(tid,u['id'],pid,item['kind'],f"{item['kind']}:{item['label']}",'credit',amount,'split_credit',meta,ts))
        receipt=f"PS-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{tid:06d}"; db.execute('INSERT INTO receipts(user_id,transaction_id,receipt_number,created_at) VALUES(?,?,?,?)',(u['id'],tid,receipt,ts)); notify(db,u['id'],'split','Pay cycle simulation completed',f"{plan['name']} was simulated. No real money was moved."); return jsonify({'id':tid,'status':'Simulated','cycle_key':cycle,'executed_at':ts,'receipt_number':receipt,'plan':plan})

@app.get('/api/transactions')
def transaction_list():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        rows=db.execute('SELECT * FROM transactions WHERE user_id=? ORDER BY executed_at DESC',(u['id'],)).fetchall(); return jsonify([{'id':r['id'],'plan_id':r['plan_id'],'plan_name':r['plan_name'],'salary':r['salary'],'total_allocated':r['total_allocated'],'remaining_balance':r['remaining_balance'],'breakdown':json.loads(r['breakdown_json']),'status':r['status'],'executed_at':r['executed_at']} for r in rows])
@app.get('/api/transactions/<int:tid>/ledger')
def transaction_ledger(tid):
    with get_db() as db:
        u=current_user(db); rows=db.execute('SELECT * FROM ledger_entries WHERE transaction_id=? AND user_id=? ORDER BY id',(tid,u['id'] if u else -1)).fetchall() if u else []
        if not u:return err('Authentication required',401)
        if not rows:return err('Ledger entries not found',404)
        entries=[]
        for r in rows: entries.append({**{k:r[k] for k in ('id','transaction_id','plan_id','account_kind','account_ref','direction','amount_kobo','entry_type','created_at')},'amount':from_cents(r['amount_kobo']),'metadata':json.loads(r['metadata_json'])})
        debit=sum(x['amount_kobo'] for x in entries if x['direction']=='debit'); credit=sum(x['amount_kobo'] for x in entries if x['direction']=='credit'); return jsonify({'transaction_id':tid,'entries':entries,'balanced':debit==credit,'debit_total_kobo':debit,'credit_total_kobo':credit})
    
def process_confirmed_payin(db, payin, result):
    """Verify a successful Paystack payment and split it exactly once."""

    reference = payin['reference']

    if result.get('reference') != reference:
        raise ValueError('Payment reference does not match.')

    if result.get('status') != 'success':
        raise ValueError('Paystack has not confirmed this payment.')

    amount_kobo = to_cents(payin['amount'], 'Pay-in amount')

    if result.get('amount') != amount_kobo:
        raise ValueError('Payment amount does not match.')

    if result.get('currency') != 'NGN':
        raise ValueError('Payment currency does not match.')

    customer = result.get('customer') or {}

    user = db.execute(
        'SELECT * FROM users WHERE id=?',
        (payin['user_id'],)
    ).fetchone()

    if not user:
        raise ValueError('Payment user does not exist.')

    if customer.get('email', '').lower() != user['email'].lower():
        raise ValueError('Payment customer does not match.')

    # Do not process an already-confirmed payment twice.
    existing = db.execute(
        'SELECT id FROM transactions WHERE payin_id=?',
        (payin['id'],)
    ).fetchone()

    if existing:
        return {'duplicate': True, 'transaction_id': existing['id']}

    if payin['status'] == 'Confirmed':
        return {'duplicate': True}

    if payin['status'] != 'Pending':
        raise ValueError('This payment is not pending.')

    # Ordinary user checkout remains a funding payment.
    # Admin salary test-pay-ins have an associated salary plan.
    if payin['plan_id'] is None:
        db.execute(
            "UPDATE payins SET status='Confirmed' WHERE id=? AND status='Pending'",
            (payin['id'],)
        )
        notify(
            db, user['id'], 'payin',
            'Payment received',
            f'Your Paystack payment of ₦{from_cents(amount_kobo):,.2f} was verified.'
        )
        return {'duplicate': False, 'split': False}

    plan_row = db.execute(
        'SELECT * FROM plans WHERE id=? AND user_id=?',
        (payin['plan_id'], user['id'])
    ).fetchone()

    if not plan_row:
        raise ValueError('The salary plan for this payment was not found.')

    plan = plan_dict(plan_row)

    if to_cents(plan['salary'], 'Plan salary') != amount_kobo:
        raise ValueError('The payment amount does not match the salary plan.')

    ts = now_iso()

    # NULL cycle_key allows a real pay-in to be recorded separately
    # from an earlier simulated plan execution.
    tid = db.execute(
        '''INSERT INTO transactions
        (user_id, plan_id, cycle_key, plan_name, salary,
         total_allocated, remaining_balance, breakdown_json,
         status, executed_at, payin_id)
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (
            user['id'],
            plan['id'],
            plan['name'],
            plan['salary'],
            plan['total_allocated'],
            plan['remaining_balance'],
            json.dumps(plan['items']),
            'Completed',
            ts,
            payin['id']
        )
    ).lastrowid

    # Every allocation has a matching debit and credit.
    for item in plan['items']:
        amount = to_cents(
            item['amount'],
            f"Ledger amount for {item['label']}",
            allow_zero=True
        )

        if amount == 0:
            continue

        meta = json.dumps({
            'label': item['label'],
            'kind': item['kind'],
            'payin_reference': reference
        }, sort_keys=True)

        db.execute(
            '''INSERT INTO ledger_entries
            (transaction_id, user_id, plan_id, account_kind,
             account_ref, direction, amount_kobo, entry_type,
             metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (
                tid, user['id'], plan['id'],
                'salary_account', 'salary',
                'debit', amount, 'split_debit', meta, ts
            )
        )

        db.execute(
            '''INSERT INTO ledger_entries
            (transaction_id, user_id, plan_id, account_kind,
             account_ref, direction, amount_kobo, entry_type,
             metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (
                tid, user['id'], plan['id'],
                item['kind'], f"{item['kind']}:{item['label']}",
                'credit', amount, 'split_credit', meta, ts
            )
        )

    receipt = (
        f"PS-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{tid:06d}"
    )

    db.execute(
        '''INSERT INTO receipts
        (user_id, transaction_id, receipt_number, created_at)
        VALUES (?, ?, ?, ?)''',
        (user['id'], tid, receipt, ts)
    )

    updated = db.execute(
        "UPDATE payins SET status='Confirmed' WHERE id=? AND status='Pending'",
        (payin['id'],)
    )

    if updated.rowcount != 1:
        raise ValueError('Payment was already processed.')

    notify(
        db,
        user['id'],
        'payin',
        'Salary received',
        f'Your salary payment of ₦{from_cents(amount_kobo):,.2f} was verified.'
    )

    notify(
        db,
        user['id'],
        'split',
        'Salary split completed',
        f'{plan["name"]} was processed successfully. Receipt: {receipt}'
    )

    return {
        'duplicate': False,
        'split': True,
        'transaction_id': tid,
        'receipt_number': receipt
    }

@app.post('/api/admin/payins/initialize')
def admin_payin_initialize():
    p = request.get_json(silent=True) or {}

    try:
        user_id = int(p.get('user_id'))
        plan_id = int(p.get('plan_id'))
        amount_kobo = to_cents(
            p.get('amount'), 'Amount', allow_zero=False
        )
    except (ValueError, TypeError):
        return err('Enter a valid user, plan and amount.')

    if amount_kobo < 10000 or amount_kobo > 100000000:
        return err('Test payment must be between ₦100 and ₦1,000,000.')

    with get_db() as db:
        admin = current_user(db)

        if not admin:
            return err('Authentication required', 401)

        if admin['role'] != 'admin':
            return err('Admin access required', 403)

        user = db.execute(
            'SELECT * FROM users WHERE id=?',
            (user_id,)
        ).fetchone()

        if not user:
            return err('User not found.', 404)

        plan_row = db.execute(
            'SELECT * FROM plans WHERE id=? AND user_id=?',
            (plan_id, user_id)
        ).fetchone()

        if not plan_row:
            return err('Salary plan not found for this user.', 404)

        plan = plan_dict(plan_row)

        if to_cents(plan['salary'], 'Plan salary') != amount_kobo:
            return err('Payment amount must match the selected salary plan.')

        reference = 'PS_ADMIN_' + secrets.token_hex(16)

        try:
            db.execute(
                '''INSERT INTO payins
                (user_id, provider_event_id, amount, status,
                 reference, received_at, plan_id, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    user_id, reference, from_cents(amount_kobo),
                    'Pending', reference, now_iso(),
                    plan_id, 'admin'
                )
            )

            checkout = paystack_request(
                'transaction/initialize',
                {
                    'email': user['email'],
                    'amount': amount_kobo,
                    'currency': 'NGN',
                    'reference': reference,
                    'callback_url': (
                        request.url_root.rstrip('/') +
                        '/paystack/callback'
                    )
                },
                method='POST'
            )

            return jsonify({
                'ok': True,
                'authorization_url': checkout['authorization_url'],
                'reference': reference
            })

        except Exception as exc:
            db.execute(
                "UPDATE payins SET status='Failed' WHERE reference=?",
                (reference,)
            )
            app.logger.exception('Admin Paystack initialization failed')
            return err(f'Paystack error: {str(exc)}', 502)
def verify_paystack_webhook(raw_body):
    secret = os.environ.get('PAYSTACK_SECRET_KEY', '').strip()
    signing_secret = os.environ.get('PAYSTACK_WEBHOOK_SECRET', '').strip()

    # New signing-secret format.
    signature_header = request.headers.get('Paystack-Signature', '')

    if signature_header and signing_secret:
        parts = {}

        for item in signature_header.split(','):
            if '=' in item:
                key, value = item.split('=', 1)
                parts.setdefault(key.strip(), []).append(value.strip())

        timestamps = parts.get('t', [])

        if timestamps:
            try:
                timestamp = int(timestamps[0])

                if abs(datetime.now(timezone.utc).timestamp() - timestamp) > 300:
                    return False

                message = str(timestamp).encode() + b'.' + raw_body

                expected = hmac.new(
                    signing_secret.encode(),
                    message,
                    hashlib.sha512
                ).hexdigest()

                for value in parts.get('v1', []):
                    if ':' not in value:
                        continue

                    _, received = value.split(':', 1)

                    if hmac.compare_digest(expected, received):
                        return True

            except (ValueError, TypeError):
                return False

    # Existing secret-key signature format.
    old_signature = request.headers.get('x-paystack-signature', '')

    if secret.startswith('sk_test_') and old_signature:
        expected = hmac.new(
            secret.encode(),
            raw_body,
            hashlib.sha512
        ).hexdigest()

        return hmac.compare_digest(expected, old_signature)

    return False
@app.get('/api/admin/payins')
def admin_payin_list():
    with get_db() as db:
        admin = current_user(db)

        if not admin:
            return err('Authentication required', 401)

        if admin['role'] != 'admin':
            return err('Admin access required', 403)

        rows = db.execute('''
            SELECT p.id, p.user_id, p.amount, p.status,
                   p.reference, p.received_at, p.source,
                   u.name, u.email, p.plan_id,
                   pl.name AS plan_name, t.id AS transaction_id
            FROM payins p
            JOIN users u ON u.id = p.user_id
            LEFT JOIN plans pl ON pl.id = p.plan_id
            LEFT JOIN transactions t ON t.payin_id = p.id
            ORDER BY p.id DESC
            LIMIT 100
        ''').fetchall()

        return jsonify([dict(row) for row in rows])
@app.post('/api/admin/payins/<int:payin_id>/cancel')
def admin_cancel_payin(payin_id):
    with get_db() as db:
        admin = current_user(db)

        if not admin:
            return err('Authentication required', 401)

        if admin['role'] != 'admin':
            return err('Admin access required', 403)

        payin = db.execute(
            'SELECT * FROM payins WHERE id=?',
            (payin_id,)
        ).fetchone()

        if not payin:
            return err('Payment not found.', 404)

        if payin['status'] != 'Pending':
            return err('Only pending payments can be cancelled.', 409)

        # Verify with Paystack before allowing local cancellation.
        try:
            result = paystack_request(
                f"transaction/verify/{payin['reference']}"
            )
        except Exception:
            app.logger.exception('Payment cancellation verification failed')
            return err('Unable to verify payment status. Try again later.', 502)

        if result.get('reference') != payin['reference']:
            return err('Payment reference mismatch.', 400)

        if result.get('status') == 'success':
            return err(
                'This payment succeeded. Refresh the payment list to update it.',
                409
            )

        if result.get('status') not in ('failed', 'abandoned'):
            return err(
                'Payment is still processing. It cannot be cancelled yet.',
                409
            )

        db.execute(
            """UPDATE payins
               SET status='Cancelled'
               WHERE id=? AND status='Pending'""",
            (payin_id,)
        )

        return jsonify({
            'ok': True,
            'status': 'Cancelled'
        })
@app.get('/admin/payins')
def admin_payins_page():
    with get_db() as db:
        admin = current_user(db)
        if not admin:
            return redirect('/admin/login')
        if admin['role'] != 'admin':
            return 'Admin access required', 403
    return render_template('admin_payins.html')


@app.get('/api/admin/payins/options')
def admin_payin_options():
    with get_db() as db:
        admin = current_user(db)
        if not admin:
            return err('Authentication required', 401)
        if admin['role'] != 'admin':
            return err('Admin access required', 403)

        users = db.execute('''
            SELECT u.id, u.name, u.email,
                   p.id AS plan_id, p.name AS plan_name, p.salary
            FROM users u
            LEFT JOIN plans p ON p.user_id = u.id
            ORDER BY u.name, p.name
        ''').fetchall()

        result = {}
        for row in users:
            uid = str(row['id'])
            if uid not in result:
                result[uid] = {
                    'id': row['id'],
                    'name': row['name'],
                    'email': row['email'],
                    'plans': []
                }

            if row['plan_id'] is not None:
                result[uid]['plans'].append({
                    'id': row['plan_id'],
                    'name': row['plan_name'],
                    'salary': row['salary']
                })

        return jsonify(list(result.values()))
    
@app.post('/api/paystack/webhook')
def paystack_webhook():
    raw_body = request.get_data(cache=True)

    if not verify_paystack_webhook(raw_body):
        return err('Invalid Paystack webhook signature.', 401)

    try:
        event = json.loads(raw_body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return err('Invalid webhook payload.', 400)

    if event.get('event') != 'charge.success':
        return jsonify({'ok': True, 'ignored': True})

    data = event.get('data') or {}
    reference = str(data.get('reference', '')).strip()

    if not reference:
        return err('Missing payment reference.', 400)

    with get_db() as db:
        payin = db.execute(
            'SELECT * FROM payins WHERE reference=?',
            (reference,)
        ).fetchone()

        if not payin:
            return jsonify({'ok': True, 'ignored': True})

        if payin['status'] == 'Confirmed':
            return jsonify({'ok': True, 'duplicate': True})

        try:
            verified = paystack_request(
                f'transaction/verify/{reference}',
                method='GET'
            )

            result = process_confirmed_payin(
                db, payin, verified
            )

            return jsonify({
                'ok': True,
                **result
            })

        except ValueError as exc:
            app.logger.warning('Paystack webhook rejected: %s', exc)
            return err(str(exc), 400)

        except Exception:
            app.logger.exception('Paystack webhook processing failed')
            return err('Payment processing failed. Paystack may retry.', 500)


@app.post('/api/paystack/initialize')
def paystack_initialize():
    p = request.get_json(silent=True) or {}

    try:
        amount_kobo = to_cents(p.get('amount'), 'Amount', allow_zero=False)
    except ValueError as exc:
        return err(str(exc))

    if amount_kobo < 10000:
        return err('Minimum funding amount is ₦100.')

    if amount_kobo > 100000000:
        return err('Maximum test funding amount is ₦1,000,000.')

    with get_db() as db:
        u = current_user(db)

        if not u:
            return err('Authentication required', 401)

        reference = 'PS_' + secrets.token_hex(16)

        try:
            db.execute(
                '''INSERT INTO payins
                (user_id, provider_event_id, amount, status, reference, received_at)
                VALUES (?, ?, ?, ?, ?, ?)''',
                (
                    u['id'],
                    reference,
                    from_cents(amount_kobo),
                    'Pending',
                    reference,
                    now_iso(),
                )
            )

            checkout = paystack_request(
                'transaction/initialize',
                {
                    'email': u['email'],
                    'amount': amount_kobo,
                    'currency': 'NGN',
                    'reference': reference,
                    'callback_url': request.url_root.rstrip('/') + '/paystack/callback',
                },
                method='POST',
            )

            return jsonify({
                'ok': True,
                'authorization_url': checkout['authorization_url'],
                'reference': reference,
            })

        except Exception as exc:
            db.execute(
                "UPDATE payins SET status='Failed' WHERE reference=?",
                (reference,)
            )
            app.logger.exception('Paystack initialization failed')
            return err('Unable to start payment. Please try again.', 502)

@app.get('/paystack/callback')
def paystack_callback():
    reference = str(request.args.get('reference', '')).strip()

    if not reference:
        return 'Missing payment reference.', 400

    with get_db() as db:
        payin = db.execute(
            'SELECT * FROM payins WHERE reference=?',
            (reference,)
        ).fetchone()

        if not payin:
            return 'Payment reference not found.', 404

        if payin['status'] == 'Confirmed':
            if payin['source'] == 'admin':
                return redirect('/admin/payins?payment=success')
            return redirect('/?paystack=success')

        if payin['status'] != 'Pending':
            return 'This payment is not pending verification.', 400

        try:
            result = paystack_request(
                f'transaction/verify/{reference}'
            )
        except Exception:
            app.logger.exception('Paystack verification failed')
            return 'Unable to verify payment. Please try again later.', 502

        if result.get('reference') != reference:
            return 'Payment reference does not match.', 400

        if result.get('status') != 'success':
            payment_status = result.get('status', '').lower()

            if payment_status in ('failed', 'abandoned'):
                db.execute(
                    "UPDATE payins SET status='Failed' WHERE reference=? AND status='Pending'",
                    (reference,)
                )

            if payin['source'] == 'admin':
             return redirect('/admin/payins?payment=failed')
            return redirect('/?paystack=failed')
        
        try:
            outcome = process_confirmed_payin(db, payin, result)
        except ValueError as exc:
            return str(exc), 400
        except Exception:
            app.logger.exception('Paystack callback processing failed')
            return 'Payment processing failed. Please contact support.', 500

        if payin['source'] == 'admin':
            return redirect('/admin/payins?payment=success')
        return redirect('/?paystack=success')

        if result.get('amount') != expected_amount:
            return 'Payment amount does not match. No funds have been credited.', 400

        if result.get('currency') != 'NGN':
            return 'Payment currency does not match.', 400

        customer = result.get('customer') or {}

        if customer.get('email', '').lower() != db.execute(
            'SELECT email FROM users WHERE id=?',
            (payin['user_id'],)
        ).fetchone()['email'].lower():
            return 'Payment customer does not match.', 400

        updated = db.execute(
            """UPDATE payins
            SET status='Confirmed'
            WHERE reference=? AND status='Pending'""",
            (reference,)
        )

        if updated.rowcount == 1:
            notify(
                db,
                payin['user_id'],
                'payin',
                'Payment received',
                f'Your Paystack payment of ₦{from_cents(expected_amount):,.2f} was verified successfully.'
            )

        return redirect('/?paystack=success')

@app.get('/api/kyc')
def kyc():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        r=db.execute('SELECT * FROM kyc_profiles WHERE user_id=?',(u['id'],)).fetchone(); return jsonify(dict(r) if r else {'status':'Not started'})
@app.post('/api/kyc/start')
def kyc_start():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        ts=now_iso(); ref=secrets.token_hex(8); db.execute("INSERT INTO kyc_profiles(user_id,status,provider,reference,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET status='In progress',provider='simulation',reference=excluded.reference,updated_at=excluded.updated_at",(u['id'],'In progress','simulation',ref,ts)); notify(db,u['id'],'kyc','Verification started','Your identity verification is in progress.'); return jsonify({'status':'In progress','reference':ref})
@app.get('/api/collection-account')
def collection_account():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        r=db.execute('SELECT * FROM collection_accounts WHERE user_id=?',(u['id'],)).fetchone()
        if not r:
            db.execute('INSERT INTO collection_accounts(user_id,account_number,account_name,created_at) VALUES(?,?,?,?)',(u['id'],'99'+str(1000000000+u['id']),u['name'],now_iso())); r=db.execute('SELECT * FROM collection_accounts WHERE user_id=?',(u['id'],)).fetchone()
        return jsonify(dict(r))
@app.post('/api/payins/webhook')
def payin_webhook():
    if os.environ.get('PAYSplit_ALLOW_SIMULATION_WEBHOOK','0')!='1':return err('Simulation pay-in intake is disabled. Enable it only in a private local test environment.',503)
    p=request.get_json(silent=True) or {}; event=str(p.get('event_id') or p.get('reference') or secrets.token_hex(8)); email=str(p.get('email','')).lower()
    with get_db() as db:
        u=db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if not u:return err('User not found',404)
        try: amount=from_cents(to_cents(p.get('amount'),'Amount',allow_zero=False))
        except ValueError as ex:return err(str(ex))
        try: db.execute('INSERT INTO payins(user_id,provider_event_id,amount,status,reference,received_at) VALUES(?,?,?,?,?,?)',(u['id'],event,amount,'Confirmed',str(p.get('reference') or event),now_iso()))
        except sqlite3.IntegrityError:return jsonify({'ok':True,'duplicate':True})
        notify(db,u['id'],'payin','Salary received',f'A confirmed pay-in of ₦{amount:,.2f} was received.'); return jsonify({'ok':True,'status':'Confirmed'}),201
@app.get('/api/wallets')
def wallet_list():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        rows=db.execute('SELECT * FROM wallets WHERE user_id=? ORDER BY created_at',(u['id'],)).fetchall()
        return jsonify([{**dict(r),'account_number':f"88{int(r['id']):08d}"} for r in rows])
@app.post('/api/wallets')
def wallet_create():
    p=request.get_json(silent=True) or {}; category=str(p.get('category') or 'Other'); allowed={'Savings','Emergency','Rent','Bills','Education','Travel','Investment','Other'}
    if category not in allowed:return err('Choose a valid wallet category')
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        wid=db.execute('INSERT INTO wallets(user_id,name,category,target,created_at) VALUES(?,?,?,?,?)',(u['id'],str(p.get('name') or category),category,p.get('target'),now_iso())).lastrowid
        row=db.execute('SELECT * FROM wallets WHERE id=?',(wid,)).fetchone()
        return jsonify({**dict(row),'account_number':f'{88*10**8+int(wid):010d}'}),201
@app.get('/api/notifications')
def notification_list():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        return jsonify([dict(r) for r in db.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY created_at DESC',(u['id'],)).fetchall()])
@app.post('/api/notifications/<int:nid>/read')
def notification_read(nid):
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        db.execute('UPDATE notifications SET read_at=? WHERE id=? AND user_id=?',(now_iso(),nid,u['id'])); return jsonify({'ok':True})
@app.get('/api/receipts/<int:tid>')
def receipt(tid):
    with get_db() as db:
        u=current_user(db); r=db.execute('SELECT r.*,t.plan_name,t.total_allocated,t.remaining_balance,t.status,t.executed_at FROM receipts r JOIN transactions t ON t.id=r.transaction_id WHERE r.transaction_id=? AND r.user_id=?',(tid,u['id'] if u else -1)).fetchone() if u else None
        if not u:return err('Authentication required',401)
        if not r:return err('Receipt not found',404)
        return jsonify(dict(r))
@app.get('/api/statements')
def statements():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        return jsonify([dict(r) for r in db.execute("SELECT substr(executed_at,1,7) month,COUNT(*) executions,SUM(total_allocated) total_allocated,SUM(remaining_balance) remaining FROM transactions WHERE user_id=? GROUP BY month ORDER BY month DESC",(u['id'],)).fetchall()])
@app.get('/api/admin/overview')
def admin_overview():
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        if u['role']!='admin':return err('Admin access required',403)
        return jsonify({'users':db.execute('SELECT COUNT(*) c FROM users').fetchone()['c'],'plans':db.execute('SELECT COUNT(*) c FROM plans').fetchone()['c'],'transactions':db.execute('SELECT COUNT(*) c FROM transactions').fetchone()['c'],'pending_kyc':db.execute("SELECT COUNT(*) c FROM kyc_profiles WHERE status IN ('In progress','Pending review','Action required','Re-verification required')").fetchone()['c']})

@app.get('/api/admin/users')
def admin_users():
    q=str(request.args.get('q','')).strip()[:100]
    with get_db() as db:
        u=current_user(db)
        if not u:return err('Authentication required',401)
        if u['role']!='admin':return err('Admin access required',403)
        rows=db.execute('''SELECT u.id,u.name,u.email,u.role,u.email_verified,u.created_at,
            COALESCE(k.status,'Not started') AS kyc_status,
            (SELECT COUNT(*) FROM wallets w WHERE w.user_id=u.id) AS wallet_count,
            (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id) AS transaction_count
            FROM users u LEFT JOIN kyc_profiles k ON k.user_id=u.id
            WHERE (?='' OR lower(u.name) LIKE lower(?) OR lower(u.email) LIKE lower(?))
            ORDER BY u.created_at DESC LIMIT 200''',(q,f'%{q}%',f'%{q}%')).fetchall()
        return jsonify([dict(r) for r in rows])

@app.get('/api/admin/users/<int:user_id>')
def admin_user_detail(user_id):
    with get_db() as db:
        actor=current_user(db)
        if not actor:return err('Authentication required',401)
        if actor['role']!='admin':return err('Admin access required',403)
        target=db.execute('SELECT id,name,email,role,email_verified,created_at,phone FROM users WHERE id=?',(user_id,)).fetchone()
        if not target:return err('User not found',404)
        kyc_row=db.execute('SELECT status,provider,updated_at FROM kyc_profiles WHERE user_id=?',(user_id,)).fetchone()
        accounts=[dict(r) for r in db.execute('SELECT id,category,name,target,balance,created_at FROM wallets WHERE user_id=? ORDER BY created_at DESC',(user_id,)).fetchall()]
        txs=[dict(r) for r in db.execute('SELECT id,plan_name,total_allocated,remaining_balance,status,executed_at FROM transactions WHERE user_id=? ORDER BY executed_at DESC LIMIT 20',(user_id,)).fetchall()]
        plans=db.execute('SELECT beneficiaries_json FROM plans WHERE user_id=?',(user_id,)).fetchall()
        beneficiary_count=sum(len(json.loads(r['beneficiaries_json'])) for r in plans)
        return jsonify({'user':dict(target),'kyc':dict(kyc_row) if kyc_row else {'status':'Not started'},'wallets':accounts,'transactions':txs,'beneficiary_count':beneficiary_count,'plan_count':len(plans)})

init_db()
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT','3000')),debug=False)
