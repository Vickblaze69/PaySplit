# PaySplit

PaySplit splits a salary the moment it arrives. A user verifies their identity, gets a dedicated salary account, and sets rules (savings, a percentage to an everyday account, fixed amounts to people). When a confirmed salary payment lands, PaySplit runs the rules in priority order and records every movement in a double-entry ledger.

Payments run in **Paystack Test Mode** and identity checks use the **Dojah sandbox**. No real money moves. Beneficiary amounts are recorded as "awaiting payout"; bank transfers to beneficiaries are not built yet.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in your own values
python app.py               # http://localhost:3000
```

Environment variables are listed in `.env.example`. Keep real keys in `.env` and in your host's secret settings only.

To receive Paystack events locally, expose the app (for example with a tunnel) and set the webhook URL in the Paystack dashboard to `https://<your-host>/api/paystack/webhook`. The callback URL is `https://<your-host>/paystack/callback`.

### Supabase setup

In Supabase, keep email confirmations on, set up Custom SMTP with a verified sender, and make sure the Confirm signup email template includes `{{ .Token }}` so users get a six-digit code. Use the project URL and publishable key only.

## How it works

| Step | What happens | Where |
|---|---|---|
| Sign up | Supabase Auth with a six-digit email code | `app.py` auth routes |
| Verify identity | Step 1 checks the NIN or BVN with Dojah. Step 2 checks a live selfie against that record. Only the ID type and last 4 digits are stored. | `/api/kyc/identity`, `/api/kyc/liveness`, `providers.py` |
| Salary account | After approval, a Paystack dedicated account is created for the user | `/api/collection-account` |
| Salary arrives | Paystack sends `charge.success`. The signature is checked, the event is stored once, the payment is verified with Paystack, then posted to the ledger as salary received | `/api/paystack/webhook`, `core.py` |
| Split | Runs automatically for verified users, or with **Run now** on a confirmed payment that has not been split yet. Never twice for the same payment. | `core.run_split`, `split_engine.py` |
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
- `app.py`: Flask routes and pages.

## Tests

```bash
python -m unittest discover -v
node --check static/app.js
```

The tests use fake Supabase, Dojah and Paystack clients, so they need no keys or network.

## Known gaps

- Beneficiary payouts are not sent; amounts wait in an "awaiting beneficiary payout" ledger account.
- Live Dojah and Paystack calls have not been run against real sandbox keys in this package; the clients are tested with recorded responses. Do a sandbox smoke test before a demo.
- No OpenAPI document yet.
- Wallets are separate from the plan; a wallet shows a balance when a rule pays into a pot of the same name.
- SQLite is for local and assessment use only.

See `PRD_ALIGNMENT.md` for the requirement-by-requirement status and `DEPLOY_PRODUCTION.md` for deployment.
