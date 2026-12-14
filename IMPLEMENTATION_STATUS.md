# PaySplit implementation status

## Delivered

PaySplit now has a complete assessment-safe application backend rather than a single-user simulation. Accounts use password hashing and HTTP-only sessions. Every financial resource carries an owner and every read/write endpoint filters by the authenticated owner. The system persists KYC state, collection accounts, pay-ins, wallets, notifications, receipts, statement aggregates, and balanced ledger entries.

Execution remains idempotent by user and pay cycle and rejects stale previews. Pay-in webhooks are idempotent by provider event ID. Admin overview access is role-gated. The original dashboard routes remain compatible with the existing frontend.

## External production configuration still required

The application does not invent access to regulated or financial providers. The following are integration boundaries, not fake claims of live connectivity:

- OAuth or a managed authentication provider for production identity and password recovery
- BVN/NIN and liveness provider for KYC verification
- Virtual-account and transfer provider for real collection/disbursement rails
- Signed webhook secret and replay protection for provider events
- Transactional email provider for verification, receipts, and notifications
- Managed database, queue/worker, rate limiting, secret manager, audit retention, and monitoring

Use `PAYSplit_REQUIRE_AUTH=1`, a high-entropy `PAYSplit_SECRET_KEY`, and a managed database before deployment. The simulation webhook is for local testing only and must not be exposed as a public payment endpoint without signature verification.

## Verification

```bash
python3 -m unittest discover -v
python3 -m py_compile app.py money.py
node --check static/app.js
```

Current result: 10 tests passing, including cross-user authorization, balanced ledger output, stale-preview protection, duplicate-cycle protection, KYC start, wallet creation, notification creation, receipt creation, statements, and idempotent pay-in handling.
