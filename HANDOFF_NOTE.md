# PaySplit Handoff Note

## Project
PaySplit is a fintech salary-routing web application. The current project lives at `/home/ubuntu/paysplit` and is a managed Webdev project with a Flask backend and a responsive vanilla HTML/CSS/JavaScript frontend.

Latest checkpoint: `97b9d6d` — `Align PaySplit with product brief and add auditable ledger`.

## What is implemented

The current build includes a responsive dashboard, plan editor, savings allocation, one percentage destination, fixed beneficiary amounts, preview-before-execute, transaction history, validation, exact integer-kobo calculations, stale-preview protection, and duplicate pay-cycle protection.

The financial domain uses `money.py` to calculate in integer minor units internally. The API converts to JSON numbers only at the boundary. The execution flow creates balanced append-only ledger entries for the salary-account debit and each destination credit. Ledger data is available at `GET /api/transactions/<transaction_id>/ledger`.

The backend includes:

- `GET /api/plans`
- `POST /api/plans`
- `PUT /api/plans/<id>`
- `GET /api/plans/<id>/preview`
- `POST /api/plans/<id>/execute`
- `GET /api/transactions`
- `GET /api/transactions/<transaction_id>/ledger`
- `GET /health`
- `GET /manus-routes.json`

Execution uses a unique cycle key and plan-version hash. A duplicate cycle returns HTTP 409. Execution against a plan changed after preview also returns HTTP 409.

## Important files

- `app.py`: Flask routes, SQLite schema, validation, plan calculations, execution, and ledger.
- `money.py`: exact kobo-based money primitives.
- `templates/index.html`: dashboard, plan builder, preview dialog, history view.
- `static/app.js`: browser state, API calls, rendering, plan editing, preview, execution, and history.
- `static/styles.css`: Ledger Noir visual system and responsive layout.
- `test_app.py`: API, validation, stale-preview, duplicate execution, and ledger tests.
- `requirements.md`: authoritative PRD-aligned product requirements.
- `PRD_ALIGNMENT.md`: traceability matrix mapping the supplied DOCX requirements to implemented and remaining work.
- `architecture.md`: architecture and design system.
- `README.md`: setup, architecture, tests, and deployment notes.
- `SUBMISSION_NOTES.md`: tool-choice write-up and reviewer walkthrough.
- `Dockerfile`: Gunicorn production container.
- `.dockerignore`: prevents local runtime files from entering container builds.

## Verification

From the project root:

```bash
python3 -m unittest discover -v
python3 -m py_compile app.py money.py
node --check static/app.js
```

The current suite has 8 passing tests. The live managed Preview was also verified for health, exact-cent allocation, stale-preview rejection, duplicate execution protection, and balanced ledger output.

To run locally:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 app.py
```

Open `http://localhost:3000`.

## Product brief alignment

The attached PRD requires real authentication, per-user authorization, KYC, a virtual collection account, HePaid sandbox payment integration, provider-signed webhooks, wallet categories, rule priorities, pay-in-triggered splits, pending/failed/partial/retry states, notifications through ZeptoMail, receipts/statements, and admin access.

Those integrations are not falsely mocked in the current build. They are documented as remaining work in `PRD_ALIGNMENT.md`. Provider secrets from the DOCX were intentionally not copied into source code or this package. Configure them through a secure project secret manager or environment variables, and rotate them if they were exposed beyond the intended assessment team.

## Recommended next task

Implement authentication and per-user ownership before adding KYC or payment integrations. The suggested order is:

1. Add real provider-backed authentication, preferably Manus OAuth for this managed Webdev project unless the assessment requires one of the listed providers.
2. Add a `users` table and secure session handling using the `webdev_app_session` contract where applicable.
3. Add ownership fields and server-side authorization to plans, beneficiaries, transactions, ledger entries, and future wallets/collection accounts.
4. Add tests proving User A cannot read, edit, or execute User B's resources.
5. Add KYC state management and gate disbursement on approved status.
6. Add HePaid collection accounts and signed webhook handling.
7. Add wallet/rule priority execution, provider transfer states, retries, notifications, receipts, statements, and admin features.

## Delivery status

The source has been checkpointed and pushed to the managed project's canonical `main` branch. The deployment contract is configured with `Dockerfile` and `/health`, but public GitHub connection, public publication, live URL handoff, and demo video still need to be completed.
