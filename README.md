# PaySplit
<<<<<<< HEAD

PaySplit is a responsive salary-allocation preview app. This package is an assessment-safe simulation: it does not connect to a bank or move real money. The supplied product contract is in `requirements.md`; implementation boundaries are documented in `PRD_ALIGNMENT.md`.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # then add your Supabase project URL and publishable key
export PAYSplit_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
python app.py
```

Open `http://localhost:3000`, create a customer account, and explore. `/login` and `/get-started` show the PDF-inspired authentication screens over the landing cover. Signup collects first/last name, email, contact number and password; the contact number is saved on the account profile. Registration now uses Supabase Auth. Supabase sends a six-digit signup code to the supplied email; enter it on the verification screen before the app creates an authenticated session. The resend control requests a new code, and the login screen can request a password-recovery email. The login screen's “Remember for 30 days” option sets a 30-day permanent session. Admin access is separate at `http://localhost:3000/admin/login`; an operator must provision an account with the `admin` role before it can sign in there. Private API access and demo-user seeding are disabled unless explicitly configured. For a private throwaway assessment only, opt into the known demo workspace with `PAYSplit_REQUIRE_AUTH=0 PAYSplit_SEED_DEMO=1`; never use either setting on a public host. Data is stored in `data/paysplit.db`.

## Included workflows

The public landing page follows the supplied PaySplit visual direction. The customer workspace includes Dashboard, Transactions, My Wallet, Split Rules and a KYC setup entry point. Wallet creation and listing use the existing authenticated wallet API. The dashboard supports salary plans, allocation validation, previews, simulated runs and history. Settings persist a user's name and phone; password changes are submitted to Supabase Auth using the signed-in session. The Figma admin design has a separate sign-in screen at `/admin/login` and role-gated, read-only Overview, Manage Users and user-detail screens at `/admin`, `/admin/users` and `/admin/users/<id>`. Admin roles are provisioned out of band; ordinary users cannot grant themselves admin access.

The simulation requires a current preview version and cycle key, rejects stale previews and duplicate plan/cycle runs, rounds percentage amounts down, labels transactions `Simulated`, and writes balanced ledger entries. No real funds are received or disbursed. A local-only pay-in simulation endpoint exists but is disabled by default and is unsigned; do not enable or expose it publicly.

## Implementation and production boundary

`app.py` contains the Flask routes and owner checks; `money.py` contains exact calculation primitives; active templates are `landing.html`, `dashboard.html`, `settings.html`, `admin_login.html` and `admin.html`. Their styles and browser behavior are in `static/`. `templates/index.html` and `static/styles.css` are retained as a legacy prototype. See `architecture.md` for the Figma references.

The app is container-ready and exposes `/health`, but it is not production financial software. Production-grade authentication hardening, rate limiting, provider-backed KYC and liveness, signed payment events, real collection accounts/transfers, integer-kobo persistence migration, retries/queues, managed storage, compliance operations and admin audit logs still require dedicated implementation, credentials and security review. Do not connect real payment rails to this build.

To provision an admin for a controlled local review, register the intended account first, then have an authorized operator assign `role='admin'` directly in the database. Never expose an unauthenticated role-assignment route.

## Verification

```bash
python3 -m unittest discover -v
python3 -m py_compile app.py money.py
node --check static/app.js
node --check static/settings.js
node --check static/admin.js
```

For deployment requirements, see `DEPLOY_PRODUCTION.md`. The deployment guide intentionally keeps `PAYSplit_ALLOW_SIMULATION_WEBHOOK=0`.


## Supabase email authentication

Set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` in your deployment environment (or local `.env`). Use the project URL and publishable key from Supabase Project Settings → API. Do not use or expose the service-role/secret key. In Supabase Authentication → Providers → Email, keep email confirmations enabled. Configure Custom SMTP in Authentication → SMTP Settings and use a verified sender in your SMTP provider. The Confirm signup email template must include `{{ .Token }}` so the user receives a six-digit code.

Registration, six-digit signup-code verification, resend, password login, and password-recovery email requests are handled by Supabase Auth. The Flask SQLite database stores PaySplit profile and workspace data; it does not verify passwords independently. Existing accounts created only in the old local preview must be recreated through Supabase Auth.
=======
PaySplit makes managing your salary easier. It helps you divide your income between savings, bills, and people you care about, so you can stay organised and keep track of where your money goes.
>>>>>>> 0811696c5e6d266a2d0d7875447af90fb9e1062c
