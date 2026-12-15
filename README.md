# PaySplit

PaySplit splits a salary the moment it arrives. A user verifies their identity, gets a dedicated salary account, and sets rules (savings, a percentage to an everyday account, fixed amounts to people). When a confirmed salary payment lands, PaySplit runs the rules in priority order and records every movement in a double-entry ledger.

Payments run in **Paystack Test Mode** and identity checks use the **Dojah sandbox**. No real money moves. Saved bank beneficiaries can be assigned independent split rules and are paid through Paystack's test transfer API; payout state is reconciled before any repeated request.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in your own values
python app.py               # http://localhost:3000
```

Environment variables are listed in `.env.example`. Keep real keys in `.env` and in your host's secret settings only.
KYC requires a stable `KYC_ENCRYPTION_KEY`: generate one with `python -c "import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"`. Store it as a secret and back it up securely; never commit it. Existing verified users are unaffected, but an in-progress verification made before this change must restart identity verification.

To receive Paystack events locally, expose the app (for example with a tunnel) and set the webhook URL in the Paystack dashboard to `https://<your-host>/api/paystack/webhook`. The callback URL is `https://<your-host>/paystack/callback`.
Set `PAYSplit_TRANSFER_SWEEP_SECRET` to at least 24 random characters and invoke `POST /api/internal/paystack/transfer-sweep` with `Authorization: Bearer <secret>` from a scheduler. The sweep is bounded to 100 items and rechecks the same Paystack reference before a request is ever retried. Signed Paystack transfer webhooks can also settle transfers. Keep this endpoint private and use only Paystack test credentials.

### Supabase setup

In Supabase, keep email confirmations on, set up Custom SMTP with a verified sender, and make sure the Confirm signup email template includes `{{ .Token }}` so users get a six-digit code. Use the project URL and publishable key only.

## How it works

| Step | What happens | Where |
|---|---|---|
| Sign up | Supabase Auth with a six-digit email code | `app.py` auth routes |
| Verify identity | Step 1 checks the NIN or BVN with Dojah and stores the number only as AES-256-GCM ciphertext. Step 2 matches the selfie against that exact ID; five failed attempts move the case to manual review. | `/api/kyc/identity`, `/api/kyc/liveness`, `security.py`, `providers.py` |
| Salary account | After approval, a Paystack dedicated account is created for the user | `/api/collection-account` |
| Salary arrives | Paystack sends `charge.success`. The signature is checked, the event is stored once, the payment is verified with Paystack, then posted to the ledger as salary received | `/api/paystack/webhook`, `core.py` |
| Bank beneficiaries | Bank list and account resolution use Paystack; account numbers are masked in list responses | `/api/paystack/banks`, `/api/paystack/resolve-account`, `/api/beneficiaries` |
| Split | Legacy plan rules remain supported. Independent rules can be listed, created, edited, activated, paused, or deleted. Previews hash active rules so stale confirmations are refused. | `/api/rules`, `/api/plans/<id>/preview`, `split_engine.py` |
| Beneficiary payout | A saved-rule allocation creates one durable transfer. Paystack success, failure/refund, reversal, webhook replay, authenticated sweep, and guarded retry are recorded in balanced journals. | `/api/transfers`, `/api/paystack/webhook`, `/api/internal/paystack/transfer-sweep` |
| Records | Transactions, receipts, notifications, balances from the ledger, CSV statements | `/api/transactions`, `/api/balances`, `/api/statements.csv` |
| Admin | Overview (including a ledger balance check), users, and test salary pay-ins for verified users with an active account | `/admin`, `/admin/payins` |

### Split rules

- Rules run by priority, 1 first and 10 last. Equal priorities run in the order they were added.
- Percentages are taken from the salary that actually arrived.
- A rule is paid in full or skipped as "Skipped - Insufficient Funds", with the amount it needed and the amount left.
- Whatever is not allocated stays in the salary account.
- All money is stored and calculated as whole kobo. Percentage amounts round down.
- Run status is Successful, Partially Completed (some rules skipped) or Failed.

### Code layout

- `split_engine.py`: the split calculation, with no database or web code.
- `ledger.py`: append-only double-entry ledger. Balances are always worked out from postings.
- `storage.py`: database schema and migrations. Older databases with naira decimals are converted to kobo on start-up.
- `core.py`: plans, KYC state, pay-ins and split runs.
- `providers.py`: Dojah and Paystack clients.
- `transfers.py`: transfer claims, reconciliation, state transitions, retry and payout ledger journals.
- `app.py`: Flask routes and pages.

## Tests

```bash
python -m unittest discover -v
node --check static/app.js
```

The tests use fake Supabase, Dojah and Paystack clients, so they need no keys or network.

## Known gaps

- Live Dojah and Paystack sandbox calls have not been run from this session; provider behavior is covered with recorded/fake responses. Run a sandbox smoke test before a demo.
- Beneficiary/rule management is API-backed; the existing screens have not yet been redesigned to expose every new endpoint.
- Reconciliation requires an operator-configured scheduler to call the authenticated sweep route; no schedule is created by this app.
- No OpenAPI document yet.
- Wallets are separate from the plan; a wallet shows a balance when a rule pays into a pot of the same name.
- SQLite is for local and assessment use only.

See `PRD_ALIGNMENT.md` for the requirement-by-requirement status and `DEPLOY_PRODUCTION.md` for deployment.
