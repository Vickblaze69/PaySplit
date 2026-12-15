from __future__ import annotations
import csv, io, json, os, secrets, sqlite3, urllib.request, urllib.error
import hmac
import hashlib
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, send_from_directory
from werkzeug.security import generate_password_hash

import core
import ledger
import providers
import storage
import security
import transfers as transfer_service
from core import DomainError, money_label, naira, notify, now_iso
from money import to_cents

BASE_DIR=Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / '.env')
except ImportError:
    pass
DATA_DIR=Path(os.environ.get('PAYSplit_DATA_DIR') or (Path('/tmp')/'paysplit' if os.environ.get('VERCEL') else BASE_DIR/'data'))
DB_PATH=Path(os.environ.get('PAYSplit_DB', DATA_DIR/'paysplit.db'))
app=Flask(__name__)
app.secret_key=os.environ.get('PAYSplit_SECRET_KEY') or secrets.token_urlsafe(48)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Lax',SESSION_COOKIE_SECURE=os.environ.get('PAYSplit_COOKIE_SECURE','0')=='1',PERMANENT_SESSION_LIFETIME=timedelta(days=30),MAX_CONTENT_LENGTH=8*1024*1024)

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
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError('Supabase could not be reached. Try again.')

def get_db():
    DB_PATH.parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(DB_PATH,timeout=15); db.row_factory=sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA busy_timeout=15000')
    from flask import has_app_context
    if has_app_context(): g.setdefault('open_dbs',[]).append(db)
    return db

@app.teardown_appcontext
def close_dbs(_exc):
    for db in g.pop('open_dbs',[]): db.close()

CHECKLIST_KEYS=('account','email','kyc','collection_account','plan','first_preview')

def init_db():
    db=get_db()
    try:
        storage.migrate(db)
        with db:
            demo=db.execute('SELECT id FROM users WHERE email=?',('demo@paysplit.local',)).fetchone()
            if not demo and os.environ.get('PAYSplit_SEED_DEMO','0')=='1':
                db.execute('INSERT INTO users(email,name,password_hash,role,email_verified,created_at) VALUES(?,?,?,?,?,?)',('demo@paysplit.local','Annah Sunday',generate_password_hash('demo-password'),'user',1,now_iso()))
            for user_row in db.execute('SELECT id FROM users').fetchall():
                for item_key in CHECKLIST_KEYS:
                    db.execute('INSERT OR IGNORE INTO setup_checklist(user_id,item_key) VALUES(?,?)',(user_row['id'],item_key))
    finally:
        db.close()

def err(message,status=400): return jsonify({'error':message}),status
def current_user(db):
    row=db.execute('SELECT * FROM users WHERE id=?',(session.get('user_id'),)).fetchone() if session.get('user_id') else None
    if row and not row['email_verified']:
        session.clear(); row=None
    if not row and os.environ.get('PAYSplit_REQUIRE_AUTH','1')=='0':
        row=db.execute('SELECT * FROM users WHERE email=?',('demo@paysplit.local',)).fetchone()
        if row: session['user_id']=row['id']
    return row

def api_route(admin=False):
    """Open a database transaction, load the signed-in user, and turn DomainError into a JSON error.
    The route gets (db, user) and runs inside one transaction: it all commits or none of it does."""
    def wrap(fn):
        @wraps(fn)
        def inner(*args,**kwargs):
            db=get_db()
            try:
                with db:
                    u=current_user(db)
                    if not u: return err('Authentication required',401)
                    if admin and u['role']!='admin': return err('Admin access required',403)
                    return fn(db,u,*args,**kwargs)
            except DomainError as exc:
                return err(str(exc),exc.status)
            except providers.ProviderNotConfigured as exc:
                return err(str(exc),503)
            finally:
                db.close()
        return inner
    return wrap

def json_body():
    p=request.get_json(silent=True)
    if not isinstance(p,dict): raise DomainError('Request body must be a JSON object')
    return p

CHECKLIST_ITEMS=(
    ('account','Create your account','Your PaySplit workspace is ready.','complete'),
    ('email','Verify your email','Confirm your email so we can keep your account secure.','preview'),
    ('kyc','Verify your identity','Confirm your NIN or BVN and take a selfie. Splits run only after this is approved.','kyc'),
    ('collection_account','Get your salary account','After verification, PaySplit opens a dedicated account number for your salary.','collection'),
    ('plan','Create your first salary plan','Choose how your salary should be allocated.','plan'),
    ('first_preview','Split your first salary','Your first confirmed salary payment is split by your plan.','preview'),
)
def ensure_checklist(db,uid):
    for item_key,_,_,_ in CHECKLIST_ITEMS: db.execute('INSERT OR IGNORE INTO setup_checklist(user_id,item_key) VALUES(?,?)',(uid,item_key))
def checklist_payload(db,u):
    ensure_checklist(db,u['id'])
    plan=db.execute('SELECT id FROM plans WHERE user_id=? LIMIT 1',(u['id'],)).fetchone()
    account=core.salary_account_row(db,u['id'])
    split=db.execute("SELECT id FROM transactions WHERE user_id=? AND payin_id IS NOT NULL LIMIT 1",(u['id'],)).fetchone()
    dynamic={'account':True,'email':bool(u['email_verified']),'kyc':core.kyc_status(db,u['id'])=='Approved','collection_account':bool(account and account['status']=='Active'),'plan':bool(plan),'first_preview':bool(split)}
    out=[]
    for item_key,title,description,kind in CHECKLIST_ITEMS:
        row=db.execute('SELECT completed,completed_at FROM setup_checklist WHERE user_id=? AND item_key=?',(u['id'],item_key)).fetchone()
        complete=dynamic[item_key] or (item_key in ('account','plan') and bool(row and row['completed']))
        out.append({'id':item_key,'title':title,'description':description,'kind':kind,'status':'complete' if complete else 'pending','completed_at':row['completed_at'] if row else None})
    completed=sum(x['status']=='complete' for x in out)
    return {'items':out,'completed':completed,'total':len(out),'percent':round(completed/len(out)*100)}

def owned_plan(db,pid,uid): return db.execute('SELECT * FROM plans WHERE id=? AND user_id=?',(pid,uid)).fetchone()
@app.after_request
def headers(r):
    r.headers.setdefault('X-Content-Type-Options','nosniff'); r.headers.setdefault('Referrer-Policy','strict-origin-when-cross-origin'); r.headers.setdefault('Permissions-Policy','camera=(self), microphone=(), geolocation=()'); return r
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
        # Re-check the current password, so an unattended signed-in browser cannot change it.
        try: supabase_request('token?grant_type=password',{'email':u['email'],'password':old})
        except ValueError:return err('Your current password is incorrect.',401)
        except RuntimeError as exc:return err(str(exc),503)
        try: supabase_request('user',{'password':new},access_token=token,method='PUT')
        except (ValueError,RuntimeError) as exc:return err(str(exc),400 if isinstance(exc,ValueError) else 503)
        notify(db,u['id'],'security','Password updated','Your account password was changed.')
        return jsonify({'ok':True})


# ------------------------------------------------------------------ setup checklist
@app.get('/api/setup-checklist')
@api_route()
def setup_checklist(db,u): return jsonify(checklist_payload(db,u))

@app.post('/api/setup-checklist/<item_key>/complete')
@api_route()
def complete_setup_item(db,u,item_key):
    if item_key not in {x[0] for x in CHECKLIST_ITEMS}: return err('Checklist item not found',404)
    # Steps backed by a provider or by real money stay truthful: they complete only when that happens.
    if item_key not in {'account','plan'}: return err('This step completes on its own when it actually happens.',409)
    ensure_checklist(db,u['id']); db.execute('UPDATE setup_checklist SET completed=1,completed_at=? WHERE user_id=? AND item_key=?',(now_iso(),u['id'],item_key)); return jsonify(checklist_payload(db,u))

# ------------------------------------------------------------------ plans and runs
@app.get('/api/plans')
@api_route()
def plans(db,u):
    auto=core.automatic_plan(db,u['id'])
    return jsonify([{**core.plan_view(r),'runs_automatically':bool(auto and auto['id']==r['id'])} for r in db.execute('SELECT * FROM plans WHERE user_id=? ORDER BY updated_at DESC, id DESC',(u['id'],)).fetchall()])

@app.post('/api/plans')
@api_route()
def create_plan(db,u):
    pid=core.save_plan(db,u['id'],json_body())
    return jsonify(core.plan_view(owned_plan(db,pid,u['id']))),201

@app.put('/api/plans/<int:pid>')
@api_route()
def update_plan(db,u,pid):
    body=json_body()
    if not owned_plan(db,pid,u['id']): return err('Plan not found',404)
    core.save_plan(db,u['id'],body,pid)
    return jsonify(core.plan_view(owned_plan(db,pid,u['id'])))

def payin_view(p):
    return {'id':p['id'],'reference':p['reference'],'amount':naira(p['amount_kobo']),'amount_kobo':p['amount_kobo'],'source':p['source'],'confirmed_at':p['confirmed_at']}

@app.get('/api/plans/<int:pid>/preview')
@api_route()
def preview(db,u,pid):
    row=owned_plan(db,pid,u['id'])
    if not row: return err('Plan not found',404)
    plan=core.plan_view(row); plan['plan_version']=core.plan_version_for_user(db,u['id'],row)
    payin=core.next_unsplit_payin(db,u['id']); kyc=core.kyc_status(db,u['id'])
    out={'mode':'preview','plan':plan,'kyc_status':kyc,'payin':payin_view(payin) if payin else None,'previewed_at':now_iso()}
    if payin:
        salary=payin['amount_kobo']; available=min(salary,max(0,ledger.balance(db,ledger.salary_account(u['id']))))
        split=core.plan_split(salary,core.rules_for_user(db,u['id'],core.plan_from_row(row)),available)
        out['split']={'salary':naira(salary),'available':naira(available),'total_allocated':naira(split.total_allocated_kobo),'remaining_balance':naira(split.remainder_kobo),'status':split.status,'items':core.allocation_items(split)}
    if kyc!='Approved': out.update(can_run=False,blocked_reason='Verify your identity before you run a split.')
    elif not payin: out.update(can_run=False,blocked_reason='There is no confirmed salary payment waiting to be split. Splits run on money that has actually arrived.')
    else: out.update(can_run=True,blocked_reason=None)
    return jsonify(out)

@app.post('/api/plans/<int:pid>/execute')
@api_route()
def execute(db,u,pid):
    p=json_body(); row=owned_plan(db,pid,u['id'])
    if not row: return err('Plan not found',404)
    if not p.get('plan_version') or not p.get('payin_id'): return err('Preview this plan first, then confirm the run from the preview.',400)
    core.require_verified(db,u['id'],'run a split')
    if p['plan_version']!=core.plan_version_for_user(db,u['id'],row): return err('This plan or one of its active rules changed after preview. Preview it again before running it.',409)
    payin=core.next_unsplit_payin(db,u['id'])
    if not payin: return err('There is no confirmed salary payment waiting to be split.',409)
    if str(p['payin_id'])!=str(payin['id']): return err('The salary payment changed after preview. Preview it again.',409)
    result=core.run_split(db,u['id'],row,payin['id'],trigger='manual')
    tx=db.execute('SELECT * FROM transactions WHERE id=?',(result['transaction_id'],)).fetchone()
    return jsonify({'id':tx['id'],**result,'executed_at':tx['executed_at'],'transaction':core.transaction_view(tx)})

@app.get('/api/transactions')
@api_route()
def transaction_list(db,u):
    rows=db.execute('SELECT * FROM transactions WHERE user_id=? ORDER BY executed_at DESC, id DESC',(u['id'],)).fetchall()
    return jsonify([core.transaction_view(r) for r in rows])

@app.get('/api/transactions/<int:tid>/ledger')
@api_route()
def transaction_ledger(db,u,tid):
    tx=db.execute('SELECT * FROM transactions WHERE id=? AND user_id=?',(tid,u['id'])).fetchone()
    if not tx: return err('Transaction not found',404)
    rows=db.execute('''SELECT j.reference,j.kind,j.description,j.created_at,p.id,p.account_code,p.direction,p.amount_kobo
        FROM ledger_journals j JOIN ledger_postings p ON p.journal_id=j.id
        WHERE j.user_id=? AND (j.transaction_id=? OR (? IS NOT NULL AND j.payin_id=?)) ORDER BY j.id,p.id''',(u['id'],tid,tx['payin_id'],tx['payin_id'])).fetchall()
    if not rows: return err('This run has no ledger entries (it moved no money).',404)
    entries=[{'id':r['id'],'journal':r['reference'],'kind':r['kind'],'description':r['description'],'account':r['account_code'],'account_label':core.account_label(r['account_code']),'direction':r['direction'],'amount_kobo':r['amount_kobo'],'amount':naira(r['amount_kobo']),'created_at':r['created_at']} for r in rows]
    debit=sum(x['amount_kobo'] for x in entries if x['direction']=='debit'); credit=sum(x['amount_kobo'] for x in entries if x['direction']=='credit')
    return jsonify({'transaction_id':tid,'entries':entries,'balanced':debit==credit,'debit_total_kobo':debit,'credit_total_kobo':credit})

@app.get('/api/balances')
@api_route()
def balances(db,u): return jsonify(core.balances_view(db,u['id']))

# ------------------------------------------------------------------ identity verification (KYC)
def kyc_view(db,uid):
    r=db.execute('SELECT * FROM kyc_profiles WHERE user_id=?',(uid,)).fetchone()
    if not r: return {'status':'Not started','identity_passed':False,'next_step':'identity'}
    status=r['status']; step='done' if status=='Approved' else ('selfie' if r['identity_passed'] else 'identity')
    attempts=int(r['liveness_attempts'] or 0)
    return {'status':status,'provider':r['provider'],'id_type':r['id_type'],'id_last4':r['id_last4'],'identity_passed':bool(r['identity_passed']),'liveness_attempts':attempts,'attempts_left':max(0,5-attempts),'message':r['message'],'updated_at':r['updated_at'],'next_step':step}

def clean_id(p):
    id_type=str(p.get('id_type') or '').strip().lower(); id_number=''.join(ch for ch in str(p.get('id_number') or '') if ch.isdigit())
    if id_type not in ('nin','bvn'): raise DomainError('Choose NIN or BVN.')
    if len(id_number)!=11: raise DomainError(f'A {id_type.upper()} is 11 digits.')
    return id_type,id_number

@app.get('/api/kyc')
@api_route()
def kyc(db,u): return jsonify(kyc_view(db,u['id']))

@app.post('/api/kyc/identity')
@api_route()
def kyc_identity(db,u):
    """Step 1: look up the NIN/BVN and keep it encrypted for the exact selfie match."""
    if core.kyc_status(db,u['id'])=='Approved': return err('Your identity is already verified.',409)
    previous=db.execute('SELECT status FROM kyc_profiles WHERE user_id=?',(u['id'],)).fetchone()
    if previous and previous['status']=='Pending review': return err('Your identity check is pending manual review.',409)
    id_type,id_number=clean_id(json_body())
    provider=providers.verification_provider()
    result=provider.check_identity(id_type,id_number)
    if result.outcome=='error': return err(result.message,502)
    if result.outcome=='not_found':
        core.set_kyc(db,u['id'],status='Action required',provider=provider.name,id_type=id_type,id_last4=id_number[-4:],identity_passed=0,message=result.message)
        return jsonify(kyc_view(db,u['id'])),422
    try: encrypted=security.seal_identifier(id_number)
    except security.EncryptionConfigurationError as exc: return err(str(exc),503)
    core.set_kyc(db,u['id'],status='In progress',provider=provider.name,reference=result.reference,id_type=id_type,id_last4=id_number[-4:],id_encrypted=encrypted,liveness_attempts=0,identity_passed=1,message='Number confirmed. Take a selfie to finish.')
    return jsonify(kyc_view(db,u['id']))

@app.post('/api/kyc/liveness')
@api_route()
def kyc_liveness(db,u):
    """Step 2: a live selfie that must match the ID record. Approval is what unlocks splits and the salary account."""
    p=json_body(); row=db.execute('SELECT * FROM kyc_profiles WHERE user_id=?',(u['id'],)).fetchone()
    if not row or not row['identity_passed'] or not row['id_encrypted']: return err('Confirm your NIN or BVN again before taking a selfie.',409)
    if row['status']=='Approved': return err('Your identity is already verified.',409)
    if row['status']=='Pending review' or int(row['liveness_attempts'] or 0)>=5: return err('Your identity check is pending manual review.',409)
    try: id_number=security.open_identifier(row['id_encrypted'])
    except security.EncryptionConfigurationError as exc: return err(str(exc),503)
    id_type=row['id_type']
    provider=providers.verification_provider()
    result=provider.check_liveness(id_type,id_number,str(p.get('selfie') or ''))
    if result.outcome=='error': return err(result.message,502)
    if result.outcome=='failed':
        attempts=int(row['liveness_attempts'] or 0)+1
        status='Pending review' if attempts>=5 else 'Action required'
        message='Five selfie attempts used. Your identity check is pending manual review.' if attempts>=5 else result.message
        core.set_kyc(db,u['id'],status=status,liveness_attempts=attempts,message=message)
        return jsonify(kyc_view(db,u['id'])),422
    core.set_kyc(db,u['id'],status='Approved',id_encrypted=None,message=None)
    notify(db,u['id'],'kyc','Identity verified','You can now receive your salary into PaySplit and run splits.',f"kyc-approved:{u['id']}")
    out=kyc_view(db,u['id']); out['salary_account']=provision_salary_account(db,u)
    return jsonify(out)

# ------------------------------------------------------------------ salary (collection) account
def salary_account_view(row):
    if not row: return {'status':'Not created','account_number':None,'account_name':None,'bank_name':None,'message':'Verify your identity to get a salary account.'}
    return {'status':row['status'],'provider':row['provider'],'account_number':row['account_number'],'account_name':row['account_name'],'bank_name':row['bank_name'],'message':row['message']}

def provision_salary_account(db,u):
    """Open (or read back) the user's dedicated salary account with the payment provider (FR-07)."""
    row=core.salary_account_row(db,u['id'])
    if row and row['status']=='Active': return salary_account_view(row)
    try:
        payments=providers.payment_provider()
    except providers.ProviderNotConfigured as exc:
        return {**salary_account_view(row),'message':str(exc)}
    names=(u['name'] or 'PaySplit User').split(); first=names[0]; last=' '.join(names[1:]) or first
    result=payments.provision_salary_account(user_id=u['id'],email=u['email'],first_name=first,last_name=last,phone=u['phone'] or '')
    core.save_salary_account(db,u['id'],payments.name,result)
    if result.status=='Active': notify(db,u['id'],'account','Salary account ready',f'Your salary account number is {result.account_number} ({result.bank_name}).',f"salary-account:{u['id']}")
    return salary_account_view(core.salary_account_row(db,u['id']))

@app.get('/api/collection-account')
@api_route()
def collection_account(db,u): return jsonify(salary_account_view(core.salary_account_row(db,u['id'])))

@app.post('/api/collection-account')
@api_route()
def collection_account_create(db,u):
    core.require_verified(db,u['id'],'get a salary account')
    view=provision_salary_account(db,u)
    if view['status']=='Failed': return jsonify({**view,'error':view.get('message') or 'Paystack could not open the salary account.'}),502
    return jsonify(view),(200 if view['status']=='Active' else 202)

# ------------------------------------------------------------------ Paystack
def verify_paystack_webhook(raw_body):
    secret = os.environ.get('PAYSTACK_SECRET_KEY', '').strip()
    signing_secret = os.environ.get('PAYSTACK_WEBHOOK_SECRET', '').strip()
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
                if abs(datetime.now(timezone.utc).timestamp() - timestamp) > 300: return False
                expected = hmac.new(signing_secret.encode(), str(timestamp).encode() + b'.' + raw_body, hashlib.sha512).hexdigest()
                for value in parts.get('v1', []):
                    received = value.split(':', 1)[1] if ':' in value else value
                    if hmac.compare_digest(expected, received): return True
            except (ValueError, TypeError):
                return False
    old_signature = request.headers.get('x-paystack-signature', '')
    if secret.startswith('sk_test_') and old_signature:
        expected = hmac.new(secret.encode(), raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, old_signature)
    return False

@app.post('/api/paystack/webhook')
def paystack_webhook():
    raw_body=request.get_data(cache=True)
    if not verify_paystack_webhook(raw_body): return err('Invalid Paystack webhook signature.',401)
    try: event=json.loads(raw_body.decode('utf-8'))
    except (ValueError,UnicodeDecodeError): return err('Invalid webhook payload.',400)
    kind=str(event.get('event') or ''); data=event.get('data') or {}
    event_id=f"{kind}:{data.get('id') or data.get('reference') or sha256_hex(raw_body)}"
    db=get_db()
    try:
        with db:
            try: db.execute('INSERT INTO webhook_events(provider,event_id,event_type,received_at) VALUES(?,?,?,?)',('paystack',event_id,kind,now_iso()))
            except sqlite3.IntegrityError: return jsonify({'ok':True,'duplicate':True})
            if kind=='charge.success': return jsonify({'ok':True,**handle_charge_success(db,data)})
            if kind in ('dedicatedaccount.assign.success','dedicatedaccount.assign.failed'): return jsonify({'ok':True,**handle_account_assignment(db,kind,data)})
            if kind in ('transfer.success','transfer.failed','transfer.reversed'): return jsonify({'ok':True,**transfer_service.handle_event(db,kind,data)})
            return jsonify({'ok':True,'ignored':True})
    except DomainError as exc:
        app.logger.warning('Paystack webhook rejected: %s',exc); return err(str(exc),exc.status)
    except (providers.ProviderError,sqlite3.OperationalError):
        # Nothing was saved (the transaction rolled back), so Paystack's retry will be processed.
        app.logger.exception('Paystack webhook processing failed'); return err('Payment processing failed. Paystack may retry.',503)
    finally: db.close()

def sha256_hex(raw): return hashlib.sha256(raw).hexdigest()[:32]

def handle_charge_success(db,data):
    reference=str(data.get('reference') or '').strip()
    if not reference: raise DomainError('Missing payment reference.')
    payin=db.execute('SELECT * FROM payins WHERE reference=?',(reference,)).fetchone()
    if payin:
        if payin['status']=='Confirmed': return {'duplicate':True}
        return core.confirm_payin(db,payin,providers.payment_provider().verify_payment(reference))
    # A bank transfer into a user's dedicated salary account has no pay-in row yet.
    if str(data.get('channel') or '')!='dedicated_nuban': return {'ignored':True,'reason':'not_a_dedicated_account_deposit'}
    code=str((data.get('customer') or {}).get('customer_code') or '')
    account=db.execute("SELECT * FROM collection_accounts WHERE provider_customer_code=? AND provider='paystack'",(code,)).fetchone() if code else None
    if not account: return {'ignored':True}
    verified=providers.payment_provider().verify_payment(reference)
    if verified.get('status')!='success' or verified.get('currency')!='NGN' or str((verified.get('customer') or {}).get('customer_code') or '')!=code:
        raise DomainError('The payment provider did not confirm this transfer.',409)
    amount=verified.get('amount')
    if isinstance(amount,bool) or not isinstance(amount,int) or amount<=0: raise DomainError('Invalid payment amount.')
    return core.record_confirmed_payin(db,user_id=account['user_id'],provider='paystack',event_id=f"paystack:{verified.get('id') or reference}",reference=reference,amount_kobo=amount,source='transfer')

def handle_account_assignment(db,kind,data):
    code=str((data.get('customer') or {}).get('customer_code') or '')
    row=db.execute("SELECT * FROM collection_accounts WHERE provider_customer_code=?",(code,)).fetchone() if code else None
    if not row: return {'ignored':True}
    acct=data.get('dedicated_account') or {}
    result=providers.ProvisionResult('Active' if kind.endswith('success') else 'Failed',code,acct.get('account_number'),acct.get('account_name'),(acct.get('bank') or {}).get('name'),'' if kind.endswith('success') else 'Paystack could not create the account.')
    core.save_salary_account(db,row['user_id'],'paystack',result)
    return {'updated':True}

def checkout_amount(p):
    try: amount=to_cents(p.get('amount'),'Amount',allow_zero=False)
    except ValueError as exc: raise DomainError(str(exc))
    if amount<10000 or amount>100000000: raise DomainError('Test payments must be between ₦100 and ₦1,000,000.')
    return amount

def start_checkout(db,user,amount,source,plan_id=None):
    payments=providers.payment_provider()
    reference=('PS_ADMIN_' if source=='admin' else 'PS_')+secrets.token_hex(16)
    try:
        url=payments.create_test_checkout(email=user['email'],amount_kobo=amount,reference=reference,callback_url=request.url_root.rstrip('/')+'/paystack/callback',metadata={'paysplit_user_id':user['id'],'source':source})
    except providers.ProviderError as exc:
        raise DomainError(f'Paystack error: {exc}',502)
    db.execute('INSERT INTO payins(user_id,provider,provider_event_id,reference,amount_kobo,status,source,plan_id,received_at) VALUES(?,?,?,?,?,?,?,?,?)',(user['id'],payments.name,reference,reference,amount,'Pending',source,plan_id,now_iso()))
    return {'ok':True,'authorization_url':url,'reference':reference}

@app.post('/api/paystack/initialize')
@api_route()
def paystack_initialize(db,u):
    amount=checkout_amount(json_body())
    core.require_verified(db,u['id'],'add money')
    return jsonify(start_checkout(db,u,amount,'user'))

@app.post('/api/admin/payins/initialize')
@api_route(admin=True)
def admin_payin_initialize(db,admin):
    p=json_body(); amount=checkout_amount(p)
    try: user_id=int(p.get('user_id'))
    except (TypeError,ValueError): return err('Choose a user.')
    user=db.execute('SELECT * FROM users WHERE id=?',(user_id,)).fetchone()
    if not user: return err('User not found.',404)
    # FR-30/FR-32: test pay-ins only for verified users who have a salary account.
    if core.kyc_status(db,user_id)!='Approved': return err('This user has not passed identity verification.',409)
    account=core.salary_account_row(db,user_id)
    if not account or account['status']!='Active': return err('This user does not have an active salary account yet.',409)
    plan_id=None
    if p.get('plan_id') not in (None,''):
        try: plan_id=int(p.get('plan_id'))
        except (TypeError,ValueError): return err('Choose a valid plan.')
        if not owned_plan(db,plan_id,user_id): return err('Salary plan not found for this user.',404)
    out=start_checkout(db,user,amount,'admin',plan_id)
    db.execute('INSERT INTO audit_log(actor_user_id,action,target,detail_json,created_at) VALUES(?,?,?,?,?)',(admin['id'],'admin_test_payin',f'user:{user_id}',json.dumps({'amount_kobo':amount,'reference':out['reference'],'plan_id':plan_id}),now_iso()))
    return jsonify(out)

@app.get('/api/admin/payins')
@api_route(admin=True)
def admin_payin_list(db,admin):
    rows=db.execute('''SELECT p.id,p.user_id,p.amount_kobo,p.status,p.reference,p.received_at,p.confirmed_at,p.source,
        u.name,u.email,p.plan_id,pl.name AS plan_name,t.id AS transaction_id,t.status AS split_status
        FROM payins p JOIN users u ON u.id=p.user_id LEFT JOIN plans pl ON pl.id=p.plan_id LEFT JOIN transactions t ON t.payin_id=p.id
        ORDER BY p.id DESC LIMIT 100''').fetchall()
    return jsonify([{**dict(r),'amount':naira(r['amount_kobo'])} for r in rows])

@app.post('/api/admin/payins/<int:payin_id>/cancel')
@api_route(admin=True)
def admin_cancel_payin(db,admin,payin_id):
    payin=db.execute('SELECT * FROM payins WHERE id=?',(payin_id,)).fetchone()
    if not payin: return err('Payment not found.',404)
    if payin['status']!='Pending': return err('Only pending payments can be cancelled.',409)
    try: result=providers.payment_provider().verify_payment(payin['reference'])
    except providers.ProviderError: return err('Unable to check the payment with Paystack. Try again later.',502)
    if result.get('reference')!=payin['reference']: return err('Payment reference mismatch.',400)
    if result.get('status')=='success': return err('This payment succeeded. It will be recorded when Paystack confirms it.',409)
    if result.get('status') not in ('failed','abandoned'): return err('Payment is still processing. It cannot be cancelled yet.',409)
    db.execute("UPDATE payins SET status='Cancelled' WHERE id=? AND status='Pending'",(payin_id,))
    return jsonify({'ok':True,'status':'Cancelled'})

@app.get('/admin/payins')
def admin_payins_page():
    with get_db() as db:
        admin=current_user(db)
        if not admin: return redirect('/admin/login')
        if admin['role']!='admin': return 'Admin access required',403
    return render_template('admin_payins.html')

@app.get('/api/admin/payins/options')
@api_route(admin=True)
def admin_payin_options(db,admin):
    rows=db.execute('''SELECT u.id,u.name,u.email,COALESCE(k.status,'Not started') AS kyc_status,c.status AS account_status,
        p.id AS plan_id,p.name AS plan_name,p.salary_kobo
        FROM users u LEFT JOIN kyc_profiles k ON k.user_id=u.id LEFT JOIN collection_accounts c ON c.user_id=u.id
        LEFT JOIN plans p ON p.user_id=u.id ORDER BY u.name,p.name''').fetchall()
    result={}
    for row in rows:
        entry=result.setdefault(row['id'],{'id':row['id'],'name':row['name'],'email':row['email'],'kyc_status':row['kyc_status'],
            'account_status':row['account_status'] or 'Not created','eligible':row['kyc_status']=='Approved' and row['account_status']=='Active','plans':[]})
        if row['plan_id'] is not None: entry['plans'].append({'id':row['plan_id'],'name':row['plan_name'],'salary':naira(row['salary_kobo'])})
    return jsonify(list(result.values()))

@app.get('/paystack/callback')
def paystack_callback():
    reference=str(request.args.get('reference','')).strip()
    if not reference: return 'Missing payment reference.',400
    db=get_db()
    try:
        with db:
            payin=db.execute('SELECT * FROM payins WHERE reference=?',(reference,)).fetchone()
            if not payin: return 'Payment reference not found.',404
            done='/admin/payins?payment=' if payin['source']=='admin' else '/dashboard?paystack='
            if payin['status']=='Confirmed': return redirect(done+'success')
            if payin['status']!='Pending': return 'This payment is not pending verification.',400
            try: result=providers.payment_provider().verify_payment(reference)
            except providers.ProviderError:
                app.logger.exception('Paystack verification failed'); return 'Unable to verify payment. Please try again later.',502
            if result.get('reference')!=reference: return 'Payment reference does not match.',400
            if result.get('status')!='success':
                if str(result.get('status','')).lower() in ('failed','abandoned'):
                    db.execute("UPDATE payins SET status='Failed' WHERE id=? AND status='Pending'",(payin['id'],))
                return redirect(done+'failed')
            core.confirm_payin(db,payin,result)
            return redirect(done+'success')
    except DomainError as exc: return str(exc),exc.status
    finally: db.close()

@app.post('/api/payins/webhook')
def payin_webhook():
    """Local-only stand-in for a bank transfer into the salary account. Off unless explicitly enabled."""
    if os.environ.get('PAYSplit_ALLOW_SIMULATION_WEBHOOK','0')!='1': return err('Simulation pay-in intake is disabled. Enable it only in a private local test environment.',503)
    token=os.environ.get('PAYSplit_SIMULATION_TOKEN','').strip()
    if len(token)<16: return err('Set PAYSplit_SIMULATION_TOKEN (16 or more characters) before using simulated pay-ins.',503)
    if not hmac.compare_digest(request.headers.get('X-Simulation-Token','').encode(),token.encode()): return err('Missing or wrong X-Simulation-Token header.',401)
    p=request.get_json(silent=True) or {}; email=str(p.get('email','')).strip().lower()
    db=get_db()
    try:
        with db:
            u=db.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
            if not u: return err('User not found',404)
            try: amount=to_cents(p.get('amount'),'Amount',allow_zero=False)
            except ValueError as ex: return err(str(ex))
            event=str(p.get('event_id') or p.get('reference') or secrets.token_hex(8))[:100]
            result=core.record_confirmed_payin(db,user_id=u['id'],provider='simulation',event_id=f'simulation:{event}',reference=f'SIM_{event}',amount_kobo=amount,source='simulation')
            if result.get('duplicate'): return jsonify({'ok':True,'duplicate':True})
            return jsonify({'ok':True,'status':'Confirmed',**result}),201
    except DomainError as exc: return err(str(exc),exc.status)
    finally: db.close()

# ------------------------------------------------------------------ wallets, notifications, receipts, statements
def wallet_view(db,uid,r):
    bal=ledger.balance(db,ledger.pot_account(uid,r['name']))
    # A plan's savings go to the user's savings account, not to a named pot. Until rules point at a wallet
    # by id (plan Step 4), the user's first Savings-category wallet shows that money, so it is never 0.
    first=db.execute("SELECT id FROM wallets WHERE user_id=? AND category='Savings' ORDER BY created_at,id LIMIT 1",(uid,)).fetchone()
    if first and first['id']==r['id']: bal+=ledger.balance(db,ledger.savings_account(uid))
    return {'id':r['id'],'name':r['name'],'category':r['category'],'target':naira(r['target_kobo']) if r['target_kobo'] else None,'target_kobo':r['target_kobo'],'balance':naira(bal),'balance_kobo':bal,'account_number':None,'created_at':r['created_at']}

@app.get('/api/wallets')
@api_route()
def wallet_list(db,u): return jsonify([wallet_view(db,u['id'],r) for r in db.execute('SELECT * FROM wallets WHERE user_id=? ORDER BY created_at',(u['id'],)).fetchall()])

@app.post('/api/wallets')
@api_route()
def wallet_create(db,u):
    p=json_body(); category=str(p.get('category') or 'Other')
    if category not in {'Savings','Emergency','Rent','Bills','Education','Travel','Investment','Other'}: return err('Choose a valid wallet category')
    name=str(p.get('name') or category).strip()[:80] or category
    target=None
    if p.get('target') not in (None,''):
        try: target=to_cents(p.get('target'),'Target',allow_zero=False)
        except ValueError as exc: return err(str(exc))
    wid=db.execute('INSERT INTO wallets(user_id,name,category,target_kobo,created_at) VALUES(?,?,?,?,?)',(u['id'],name,category,target,now_iso())).lastrowid
    return jsonify(wallet_view(db,u['id'],db.execute('SELECT * FROM wallets WHERE id=?',(wid,)).fetchone())),201

def beneficiary_view(row):
    return {'id':row['id'],'name':row['name'],'category':row['category'],'bank_name':row['bank_name'],
            'account_name':row['account_name'],'account_last4':row['account_number'][-4:],
            'created_at':row['created_at'],'archived':bool(row['archived_at'])}

@app.get('/api/paystack/banks')
@api_route()
def paystack_banks(db,u):
    try: return jsonify(providers.payment_provider().list_banks())
    except providers.ProviderError as exc: return err(str(exc),502)

@app.post('/api/paystack/resolve-account')
@api_route()
def paystack_resolve_account(db,u):
    p=json_body(); number=str(p.get('account_number') or '').strip(); bank=str(p.get('bank_code') or '').strip()
    if not number.isascii() or not number.isdigit() or len(number)!=10: return err('Enter a valid 10-digit account number.')
    if not bank: return err('Choose a bank.')
    try: result=providers.payment_provider().resolve_account(bank_code=bank,account_number=number)
    except providers.ProviderError as exc: return err(str(exc),502)
    return (jsonify(result),200) if result.get('ok') else (jsonify(result),422)

@app.get('/api/beneficiaries')
@api_route()
def beneficiary_list(db,u):
    rows=db.execute('SELECT * FROM beneficiaries WHERE user_id=? AND archived_at IS NULL ORDER BY created_at,id',(u['id'],)).fetchall()
    return jsonify([beneficiary_view(r) for r in rows])

@app.post('/api/beneficiaries')
@api_route()
def beneficiary_create(db,u):
    p=json_body(); name=str(p.get('name') or '').strip(); category=str(p.get('category') or 'personal').strip()[:40]
    bank_code=str(p.get('bank_code') or '').strip(); bank_name=str(p.get('bank_name') or '').strip()[:80]
    account_number=str(p.get('account_number') or '').strip()
    if not name or len(name)>80: return err('Beneficiary name is required (maximum 80 characters).')
    if not account_number.isascii() or not account_number.isdigit() or len(account_number)!=10: return err('Enter a valid 10-digit account number.')
    if not bank_code or not bank_name: return err('Choose a verified bank.')
    if db.execute('SELECT 1 FROM beneficiaries WHERE user_id=? AND account_number=? AND archived_at IS NULL',(u['id'],account_number)).fetchone(): return err('This bank account is already saved.',409)
    try:
        resolved=providers.payment_provider().resolve_account(bank_code=bank_code,account_number=account_number)
        if not resolved.get('ok'): return err(resolved.get('reason') or 'Bank account could not be verified.',422)
        created=providers.payment_provider().create_recipient(name=name,account_number=account_number,bank_code=bank_code)
    except providers.ProviderError as exc: return err(str(exc),502)
    if not created.get('ok') or not created.get('recipient_code'): return err(created.get('reason') or 'Paystack could not save this recipient.',502)
    if db.execute('SELECT COUNT(*) FROM beneficiaries WHERE user_id=? AND archived_at IS NULL',(u['id'],)).fetchone()[0]>=core.MAX_BENEFICIARIES: return err('You have reached the saved-beneficiary limit.',409)
    bid=db.execute('INSERT INTO beneficiaries(user_id,name,category,bank_code,bank_name,account_number,account_name,recipient_code,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
        (u['id'],name,category,bank_code,bank_name,account_number,str(resolved.get('account_name') or name)[:100],created['recipient_code'],now_iso())).lastrowid
    return jsonify(beneficiary_view(db.execute('SELECT * FROM beneficiaries WHERE id=?',(bid,)).fetchone())),201

def rule_view(row):
    return {'id':row['id'],'name':row['name'],'destination_type':row['destination_type'],'wallet_id':row['wallet_id'],
            'beneficiary_id':row['beneficiary_id'],'method':row['method'],'amount_kobo':row['amount_kobo'],
            'percent_bps':row['percent_bps'],'priority':row['priority'],'status':row['status'],
            'created_at':row['created_at'],'updated_at':row['updated_at']}

@app.get('/api/rules')
@api_route()
def rule_list(db,u):
    rows=db.execute('SELECT * FROM split_rules WHERE user_id=? ORDER BY priority,created_at,id',(u['id'],)).fetchall()
    return jsonify([rule_view(r) for r in rows])

@app.put('/api/rules/<int:rid>')
@api_route()
def rule_update(db,u,rid):
    row=db.execute('SELECT * FROM split_rules WHERE id=? AND user_id=?',(rid,u['id'])).fetchone()
    if not row: return err('Rule not found.',404)
    p=json_body(); method=str(p.get('method') or row['method'])
    if method not in ('fixed','percentage'): return err('Choose a valid allocation method.')
    try:
        priority=core._priority(p.get('priority',row['priority']),5,'rule')
        amount=to_cents(p.get('amount'),'Amount',allow_zero=False) if method=='fixed' else None
        bps=core.percentage_to_basis_points(p.get('percentage'),'Percentage') if method=='percentage' else None
    except (ValueError,DomainError) as exc: return err(str(exc))
    if row['status']=='active' and method=='percentage':
        active=db.execute("SELECT COALESCE(SUM(percent_bps),0) FROM split_rules WHERE user_id=? AND status='active' AND method='percentage' AND id!=?",(u['id'],rid)).fetchone()[0]
        if active+bps>10000: return err('Active percentage rules cannot exceed 100%.',409)
    name=str(p.get('name') or row['name']).strip()[:80]
    db.execute('UPDATE split_rules SET name=?,method=?,amount_kobo=?,percent_bps=?,priority=?,updated_at=? WHERE id=? AND user_id=?',
        (name,method,amount,bps,priority,now_iso(),rid,u['id']))
    return jsonify(rule_view(db.execute('SELECT * FROM split_rules WHERE id=?',(rid,)).fetchone()))

@app.delete('/api/rules/<int:rid>')
@api_route()
def rule_delete(db,u,rid):
    row=db.execute('SELECT id FROM split_rules WHERE id=? AND user_id=?',(rid,u['id'])).fetchone()
    if not row: return err('Rule not found.',404)
    db.execute('DELETE FROM split_rules WHERE id=? AND user_id=?',(rid,u['id']))
    return jsonify({'deleted':True,'id':rid})

@app.delete('/api/beneficiaries/<int:bid>')
@api_route()
def beneficiary_archive(db,u,bid):
    row=db.execute('SELECT id FROM beneficiaries WHERE id=? AND user_id=? AND archived_at IS NULL',(bid,u['id'])).fetchone()
    if not row: return err('Beneficiary not found.',404)
    if db.execute("SELECT 1 FROM split_rules WHERE user_id=? AND beneficiary_id=? AND status='active'",(u['id'],bid)).fetchone():
        return err('Pause this beneficiary’s active split rule before archiving.',409)
    db.execute('UPDATE beneficiaries SET archived_at=? WHERE id=? AND user_id=?',(now_iso(),bid,u['id']))
    return jsonify({'archived':True,'id':bid})

@app.post('/api/rules')
@api_route()
def rule_create(db,u):
    p=json_body(); kind=str(p.get('destination_type') or ''); method=str(p.get('method') or '')
    if kind not in ('wallet','beneficiary') or method not in ('fixed','percentage'): return err('Choose a valid destination and allocation method.')
    try: dest_id=int(p.get('destination_id')); priority=core._priority(p.get('priority'),5,'rule')
    except (ValueError,TypeError,DomainError) as exc: return err(str(exc) or 'Choose a valid destination.')
    if kind=='wallet': dest=db.execute('SELECT * FROM wallets WHERE id=? AND user_id=?',(dest_id,u['id'])).fetchone()
    else: dest=db.execute('SELECT * FROM beneficiaries WHERE id=? AND user_id=? AND archived_at IS NULL',(dest_id,u['id'])).fetchone()
    if not dest: return err('Destination not found.',404)
    name=str(p.get('name') or dest['name']).strip()[:80]
    amount=bps=None
    try:
        if method=='fixed': amount=to_cents(p.get('amount'),'Amount',allow_zero=False)
        else: bps=core.percentage_to_basis_points(p.get('percentage'),'Percentage')
    except (ValueError,AttributeError) as exc: return err(str(exc))
    ts=now_iso()
    try:
        rid=db.execute('INSERT INTO split_rules(user_id,name,destination_type,wallet_id,beneficiary_id,method,amount_kobo,percent_bps,priority,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,? ,\'draft\',?,?)',
            (u['id'],name,kind,dest_id if kind=='wallet' else None,dest_id if kind=='beneficiary' else None,method,amount,bps,priority,ts,ts)).lastrowid
    except sqlite3.IntegrityError: return err('A rule already exists for this destination.',409)
    return jsonify(rule_view(db.execute('SELECT * FROM split_rules WHERE id=?',(rid,)).fetchone())),201

@app.post('/api/rules/<int:rid>/activate')
@api_route()
def rule_activate(db,u,rid):
    core.require_verified(db,u['id'],'activate a split rule')
    row=db.execute('SELECT * FROM split_rules WHERE id=? AND user_id=?',(rid,u['id'])).fetchone()
    if not row: return err('Rule not found.',404)
    if row['method']=='percentage':
        active=db.execute("SELECT COALESCE(SUM(percent_bps),0) FROM split_rules WHERE user_id=? AND status='active' AND method='percentage' AND id!=?",(u['id'],rid)).fetchone()[0]
        if active+row['percent_bps']>10000: return err('Active percentage rules cannot exceed 100%.',409)
    ts=now_iso(); db.execute("UPDATE split_rules SET status='active',updated_at=? WHERE id=? AND user_id=?",(ts,rid,u['id']))
    return jsonify(rule_view(db.execute('SELECT * FROM split_rules WHERE id=?',(rid,)).fetchone()))

@app.post('/api/rules/<int:rid>/pause')
@api_route()
def rule_pause(db,u,rid):
    row=db.execute('SELECT * FROM split_rules WHERE id=? AND user_id=?',(rid,u['id'])).fetchone()
    if not row: return err('Rule not found.',404)
    db.execute("UPDATE split_rules SET status='paused',updated_at=? WHERE id=? AND user_id=?",(now_iso(),rid,u['id']))
    return jsonify(rule_view(db.execute('SELECT * FROM split_rules WHERE id=?',(rid,)).fetchone()))

@app.get('/api/transfers')
@api_route()
def transfer_list(db,u):
    rows=db.execute('SELECT t.*,b.name AS beneficiary_name,b.bank_name,a.transaction_id FROM transfers t JOIN beneficiaries b ON b.id=t.beneficiary_id JOIN split_allocations a ON a.id=t.allocation_id WHERE t.user_id=? ORDER BY t.created_at DESC,t.id DESC',(u['id'],)).fetchall()
    return jsonify([{'id':r['id'],'transaction_id':r['transaction_id'],'beneficiary_name':r['beneficiary_name'],'bank_name':r['bank_name'],
        'attempt':r['attempt'],'amount_kobo':r['amount_kobo'],'status':r['status'],'failure_reason':r['failure_reason'],
        'created_at':r['created_at'],'settled_at':r['settled_at']} for r in rows])

@app.post('/api/transfers/<int:tid>/retry')
@api_route()
def transfer_retry(db,u,tid):
    core.require_verified(db,u['id'],'retry a beneficiary payout')
    try: new_id=transfer_service.create_retry(db,u['id'],tid)
    except ValueError as exc: return err(str(exc),409 if 'low' not in str(exc) else 422)
    return jsonify({'id':new_id,'status':'pending'}),201

@app.post('/api/internal/paystack/transfer-sweep')
def transfer_sweep():
    secret=os.environ.get('PAYSplit_TRANSFER_SWEEP_SECRET','').strip()
    if len(secret)<24: return err('Transfer sweep is not configured.',503)
    if not hmac.compare_digest(request.headers.get('Authorization',''),f'Bearer {secret}'): return err('Unauthorized.',401)
    db=get_db()
    try:
        ids=[r[0] for r in db.execute("SELECT id FROM transfers WHERE status IN ('pending','retrying') ORDER BY created_at,id LIMIT 100").fetchall()]
        output=[]
        for tid in ids:
            try:
                with db: output.append(transfer_service.process(db,tid,providers.payment_provider()))
            except providers.ProviderError as exc:
                db.execute("UPDATE transfers SET status='retrying',failure_reason=? WHERE id=?",(str(exc)[:400],tid)); db.commit()
                output.append({'id':tid,'status':'retrying'})
        return jsonify({'processed':len(output),'results':output})
    finally: db.close()

@app.get('/api/notifications')
@api_route()
def notification_list(db,u): return jsonify([dict(r) for r in db.execute('SELECT id,kind,title,body,read_at,created_at FROM notifications WHERE user_id=? ORDER BY created_at DESC, id DESC',(u['id'],)).fetchall()])

@app.post('/api/notifications/<int:nid>/read')
@api_route()
def notification_read(db,u,nid):
    db.execute('UPDATE notifications SET read_at=? WHERE id=? AND user_id=?',(now_iso(),nid,u['id'])); return jsonify({'ok':True})

@app.get('/api/receipts/<int:tid>')
@api_route()
def receipt(db,u,tid):
    r=db.execute('SELECT r.receipt_number,r.created_at,t.* FROM receipts r JOIN transactions t ON t.id=r.transaction_id WHERE r.transaction_id=? AND r.user_id=?',(tid,u['id'])).fetchone()
    if not r: return err('Receipt not found',404)
    return jsonify({'receipt_number':r['receipt_number'],'issued_at':r['created_at'],**core.transaction_view(r)})

@app.get('/api/statements')
@api_route()
def statements(db,u):
    rows=db.execute("SELECT substr(executed_at,1,7) month,COUNT(*) executions,SUM(total_allocated_kobo) allocated,SUM(remaining_kobo) remaining FROM transactions WHERE user_id=? AND payin_id IS NOT NULL GROUP BY month ORDER BY month DESC",(u['id'],)).fetchall()
    return jsonify([{'month':r['month'],'executions':r['executions'],'total_allocated':naira(r['allocated']),'total_allocated_kobo':r['allocated'],'remaining':naira(r['remaining']),'remaining_kobo':r['remaining']} for r in rows])

@app.get('/api/statements.csv')
@api_route()
def statement_csv(db,u):
    """Every ledger movement on the user's accounts (FR-22). ?month=YYYY-MM narrows it to one month."""
    month=str(request.args.get('month','')).strip()
    if month and not (len(month)==7 and month[4]=='-' and month[:4].isdigit() and month[5:].isdigit()): return err('Use month=YYYY-MM.')
    rows=db.execute('''SELECT j.created_at,j.reference,j.kind,j.description,p.account_code,p.direction,p.amount_kobo
        FROM ledger_postings p JOIN ledger_journals j ON j.id=p.journal_id
        WHERE p.account_code LIKE ? AND (?='' OR substr(j.created_at,1,7)=?) ORDER BY j.id,p.id''',(f"user:{u['id']}:%",month,month)).fetchall()
    out=io.StringIO(); w=csv.writer(out)
    w.writerow(['Date','Reference','Type','Account','Money in (NGN)','Money out (NGN)','Description'])
    for r in rows:
        money_in=r['amount_kobo'] if r['direction']=='credit' else 0; money_out=r['amount_kobo'] if r['direction']=='debit' else 0
        w.writerow([r['created_at'][:19].replace('T',' '),r['reference'],r['kind'],core.account_label(r['account_code']),core.naira_text(money_in) if money_in else '',core.naira_text(money_out) if money_out else '',safe_csv(r['description'])])
    name=f"paysplit-statement-{month or 'all'}.csv"
    return Response(out.getvalue(),mimetype='text/csv',headers={'Content-Disposition':f'attachment; filename="{name}"'})

def safe_csv(text):
    # Stop spreadsheet apps from treating a description as a formula.
    text=str(text or '')
    return "'"+text if text[:1] in ('=','+','-','@') else text

# ------------------------------------------------------------------ admin
@app.get('/api/admin/overview')
@api_route(admin=True)
def admin_overview(db,u):
    count=lambda sql: db.execute(sql).fetchone()[0]
    return jsonify({'users':count('SELECT COUNT(*) FROM users'),'plans':count('SELECT COUNT(*) FROM plans'),'transactions':count('SELECT COUNT(*) FROM transactions'),
        'pending_kyc':count("SELECT COUNT(*) FROM kyc_profiles WHERE status IN ('In progress','Pending review','Action required','Re-verification required')"),
        'verified':count("SELECT COUNT(*) FROM kyc_profiles WHERE status='Approved'"),
        'total_salary_paid':naira(count("SELECT COALESCE(SUM(amount_kobo),0) FROM payins WHERE status='Confirmed'")),
        'ledger_balanced':ledger.trial_balance(db)==0})

@app.get('/api/admin/users')
@api_route(admin=True)
def admin_users(db,u):
    q=str(request.args.get('q','')).strip()[:100]
    rows=db.execute('''SELECT u.id,u.name,u.email,u.role,u.email_verified,u.created_at,
        COALESCE(k.status,'Not started') AS kyc_status,
        (SELECT COUNT(*) FROM wallets w WHERE w.user_id=u.id) AS wallet_count,
        (SELECT COUNT(*) FROM transactions t WHERE t.user_id=u.id) AS transaction_count,
        COALESCE(c.status,'Not opened') AS salary_account_status,c.bank_name AS salary_bank,c.account_number AS salary_account_number,
        (SELECT COALESCE(SUM(p.amount_kobo),0) FROM payins p WHERE p.user_id=u.id AND p.status='Confirmed') AS total_paid_kobo,
        (SELECT MAX(p.confirmed_at) FROM payins p WHERE p.user_id=u.id AND p.status='Confirmed') AS last_paid_at,
        (SELECT p.amount_kobo FROM payins p WHERE p.user_id=u.id AND p.status='Confirmed' ORDER BY p.confirmed_at DESC,p.id DESC LIMIT 1) AS last_salary_kobo
        FROM users u LEFT JOIN kyc_profiles k ON k.user_id=u.id LEFT JOIN collection_accounts c ON c.user_id=u.id
        WHERE (?='' OR lower(u.name) LIKE lower(?) OR lower(u.email) LIKE lower(?))
        ORDER BY u.created_at DESC LIMIT 200''',(q,f'%{q}%',f'%{q}%')).fetchall()
    out=[]
    for r in rows:
        d=dict(r); number=d.pop('salary_account_number') or ''
        d['salary_account_last4']=number[-4:] if number else None
        d['total_paid']=naira(d['total_paid_kobo']); d['last_salary']=naira(d['last_salary_kobo']) if d['last_salary_kobo'] is not None else None
        out.append(d)
    return jsonify(out)

@app.get('/api/admin/users/<int:user_id>')
@api_route(admin=True)
def admin_user_detail(db,actor,user_id):
    target=db.execute('SELECT id,name,email,role,email_verified,created_at,phone FROM users WHERE id=?',(user_id,)).fetchone()
    if not target: return err('User not found',404)
    kyc_row=db.execute('SELECT status,provider,id_type,id_last4,updated_at FROM kyc_profiles WHERE user_id=?',(user_id,)).fetchone()
    accounts=[wallet_view(db,user_id,r) for r in db.execute('SELECT * FROM wallets WHERE user_id=? ORDER BY created_at DESC',(user_id,)).fetchall()]
    txs=[core.transaction_view(r) for r in db.execute('SELECT * FROM transactions WHERE user_id=? ORDER BY executed_at DESC LIMIT 20',(user_id,)).fetchall()]
    plans=db.execute('SELECT * FROM plans WHERE user_id=? ORDER BY updated_at DESC, id DESC',(user_id,)).fetchall()
    auto=core.automatic_plan(db,user_id)
    plan_views=[{'id':r['id'],'name':r['name'],'salary':naira(r['salary_kobo']),'items':core.plan_view(r)['items'],'runs_automatically':bool(auto and auto['id']==r['id'])} for r in plans]
    beneficiaries=[]
    for r in plans:
        for b in json.loads(r['beneficiaries_json']):
            acct=str(b.get('account_number') or '')
            beneficiaries.append({'plan':r['name'],'name':b.get('name'),'bank':b.get('bank') or b.get('bank_name'),'account_last4':acct[-4:] if acct else None,'amount':naira(int(b.get('amount_kobo') or 0))})
    beneficiary_count=len(beneficiaries)
    return jsonify({'user':dict(target),'kyc':dict(kyc_row) if kyc_row else {'status':'Not started'},'salary_account':salary_account_view(core.salary_account_row(db,user_id)),
        'balances':core.balances_view(db,user_id),'wallets':accounts,'transactions':txs,'beneficiary_count':beneficiary_count,'plan_count':len(plans),'plans':plan_views,'beneficiaries':beneficiaries})

init_db()
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT','3000')),debug=False)
