# What changed in this update

This update moves PaySplit from a preview that pretended to split salary to one that splits real (test-mode) salary payments once they are confirmed. Below is what changed and why, in plain words.

## Money and the split

- **New split engine (`split_engine.py`).** Rules now run in priority order (1 first, 10 last; ties run in the order they were added). Each rule is paid in full or skipped with "Skipped - Insufficient Funds", showing what it needed and what was left. The leftover stays in the salary account. Why: the PRD requires this, and the old code just subtracted everything at once.
- **Whole kobo everywhere (`storage.py`).** Money was stored as decimals (REAL), which can drift. All amounts are now stored as whole kobo, and an older database is converted automatically on start-up.
- **Double-entry ledger (`ledger.py`).** Every salary receipt and every split is written as a balanced journal. Ledger rows cannot be edited or deleted, and balances are always worked out from the ledger. The admin overview shows whether the ledger balances.
- **Splits run on confirmed salary only.** "Run now" now picks a real confirmed payment that has not been split yet and can never split the same payment twice. When a payment is confirmed for a verified user, the split runs on its own.

## Identity and accounts

- **KYC with Dojah (sandbox).** Two steps: check the NIN or BVN, then a live selfie matched to that record. Only the ID type and its last 4 digits are kept. The old "start KYC" button only changed a label.
- **KYC is enforced on the server.** Splits, the salary account and pay-ins are refused until the user is Approved.
- **Real salary account.** After approval, a Paystack dedicated account (test mode) is created. This replaces the "demo account number".

## Payments

- **Paystack webhook hardened.** The signature is checked, each event is processed once, and the payment is re-verified with Paystack before it counts. Transfers into the dedicated account are recognised too.
- **Admin pay-ins** are only allowed for users who are verified and have an active salary account, and every admin pay-in is written to an audit log.
- Live Paystack keys are refused; only `sk_test_` keys work.

## Other fixes

- CSV statement download (`/api/statements.csv`), with protection against spreadsheet formulas in cells.
- Changing your password now checks your current password first.
- Database connections are closed properly after each request.
- Screens updated: priority fields in the plan editor, skipped rules shown with reasons, a two-step KYC dialog, the salary account card, "Run now" instead of "Simulate cycle", new history filters, and the admin pay-in page shows who is eligible.
- Escaped user names on the admin pay-in page (they were inserted as raw HTML).
- Removed leftover backup files (`*.bak`, `*.before-*`, `*.pre-*`), the unused `templates/index.html` and `static/styles.css`, and a broken `PaySplit` submodule entry.
- README rewritten (it had an unresolved merge conflict). `PRD_ALIGNMENT.md` updated. `IMPLEMENTATION_STATUS.md` and `HANDOFF_NOTE.md` removed because they described the old simulation. `.env.example` lists the new Dojah and Paystack settings with no values.

## How to run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in your own keys
python app.py               # http://localhost:3000
```

For Paystack, set the webhook URL in the dashboard to `https://<your-host>/api/paystack/webhook`. Dojah sandbox test numbers: NIN 70123456789, BVN 22222222222.

## How to test

```bash
python -m unittest discover -v
node --check static/app.js
```

54 tests pass. They use fake Supabase, Dojah and Paystack clients, so no keys are needed.

## Not done yet

- Beneficiary payouts are recorded as "awaiting payout"; no bank transfer is sent.
- The Dojah and Paystack clients have not been run against real sandbox keys; do a quick sandbox test before a demo.
- No OpenAPI document.
- SQLite is for local and assessment use only.

## How to commit

Some old files were deleted, so copy the update into a clean checkout rather than over the old files:

```bash
git clone https://github.com/Vickblaze69/PaySplit.git
cd PaySplit
git rm -rq .                         # clears the old files; history in .git stays
cp -r ../PaySplit-updated/. .        # the unzipped folder
git add -A
git status                           # check the new, changed and removed files
git commit -m "Split confirmed salary by priority with a kobo ledger, Dojah KYC and Paystack accounts"
```

## Bug fixes (plan Step 1)

- Settings: changing your password no longer shows an error after it succeeds. The form was read after the request finished, when the browser had already cleared it.
- Admin sign-in: a customer who tries the admin page is signed out again instead of being left signed in.
- Admin pages: an expired admin session goes to `/admin/login`, and Sign out returns there too.
- Simulated pay-ins (`/api/payins/webhook`, local testing only) now also need `PAYSplit_SIMULATION_TOKEN` (16+ characters) sent as the `X-Simulation-Token` header. Without it, anyone who knew a user's email could credit them.
- Wallets: the plan's savings now show in the user's first Savings wallet instead of every wallet showing 0. A later step links rules to wallets by id.
- Plans: one function (`core.automatic_plan`) picks the plan a salary is split with, and `/api/plans` marks it with `runs_automatically`, so the screen and the automatic split always agree. A later step replaces this with Active rules.
- Admin: the directory shows the real salary account, total paid, last pay date and last salary amount; the overview shows total confirmed salary; user detail lists plans and beneficiaries (account numbers masked). Country stays "Not collected yet" until sign-up asks for it. "Simulated" labels removed.
- Settings: the email help text no longer says "preview".
- 8 new tests (62 in total).
