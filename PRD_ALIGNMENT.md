# PaySplit PRD alignment and handoff

This package is an assessment-safe simulation, not a live banking product. The matrix records what is implemented in this source tree and what remains before production use.

| PRD area | Current state | Evidence / remaining work |
|---|---|---|
| Public landing page and responsive salary dashboard | Implemented as a frontend preview | `templates/landing.html`, `templates/dashboard.html`, `static/landing.css`, `static/dashboard.css`; the linked Figma file exposes multiple admin frames as well. |
| Plan builder, allocation preview, history | Implemented | `/api/plans`, preview, simulated run, and transaction history. Execution requires an unexpired current-cycle key and plan-version hash. |
| Safe financial calculation | Implemented in calculation layer | `money.py` uses integer kobo for the calculation primitives; percentage allocations round down. Several SQLite domain tables still persist monetary values as `REAL`, so this is not yet a fully integer-kobo persistence model. |
| Simulated ledger, receipts and monthly summaries | Implemented for local assessment | Simulations create balanced ledger entries and receipts. These are records of a simulation only, not proof of an external transfer. |
| Authentication and user ownership | Implemented locally, not production-grade | Password-hashed registration/login, HTTP-only signed sessions, private API access by default, and user-owner scoping. Production still needs a managed identity provider, verification/reset, rate limiting, robust secret management, monitoring, and CSRF review. |
| Profile and password settings | Implemented locally | Profile name/phone updates persist; password changes validate the current password and store a new hash. Email changes are intentionally read-only pending verification support. |
| Admin overview, user directory, user detail | Read-only admin UI/API implemented | `/admin`, `/admin/users`, `/admin/users/<id>` and `/api/admin/*`; role-gated. Admin roles must be provisioned out of band; no self-service privilege escalation exists. Data exposed here is limited to admin users. |
| Email verification and notifications | Partially implemented | Signup OTP verification, resend, password login, and recovery-email requests use Supabase Auth. Notifications are persisted in-app; delivery retries and recovery-link completion need production hardening. |
| KYC/BVN/NIN and liveness | Simulation placeholder only | Current KYC start sets `In progress` with provider=`simulation`. No identity documents are collected and no actual validation occurs. |
| Dedicated collection accounts and payment-in webhooks | Simulation placeholder only; endpoint disabled by default | Simulation endpoint is unsigned and must only be enabled privately with `PAYSplit_ALLOW_SIMULATION_WEBHOOK=1`. A real provider, signed webhook verification, replay controls, and reconciliation are required. A simulated pay-in does not automatically trigger a split. |
| Wallets, beneficiary management, prioritized rules | Partially implemented | Dashboard plan builder supports savings, a percentage destination, and fixed beneficiary amounts. The separate wallet endpoint supports category records, but full per-destination prioritized rules, bank lookup, and source-pay-in semantics remain. |
| Split execution and KYC gating | Simulation only | The UI and API label execution `Simulated`; no real money is moved. Real disbursement must be blocked on confirmed funds and approved KYC, and requires provider adapters, queueing, idempotency, failure/retry state machines, and reconciliation. |
| Admin actions, audit logs, statements exports | Incomplete | The admin interface is read-only; no salary-pay-in actions or audit log exists. Statements are JSON summaries only; no CSV/PDF export. |
| Production delivery | Not complete | Requires a managed database with integer money columns, identity/KYC/payment/email providers, secrets, webhook verification, job queue, security review, backups, and operational monitoring. No hosting deployment is made by this repair. |

## Security configuration

- Private API access is required by default. `PAYSplit_REQUIRE_AUTH=0` enables the local demo fallback and must not be used on a public host.
- Set a high-entropy `PAYSplit_SECRET_KEY`; use `PAYSplit_COOKIE_SECURE=1` behind HTTPS.
- The local simulation webhook is disabled by default. Never expose it publicly; it does not verify provider signatures.
- The bundled SQLite file and seeded account are for evaluation only. Do not reuse them as production identity or financial records.

## Local verification

```bash
python3 -m unittest discover -v
python3 -m py_compile app.py money.py
node --check static/app.js
node --check static/settings.js
node --check static/admin.js
```

Tests exercise plan validation, round-down boundaries, stale and tampered preview protection, idempotency, profile/password updates, owner access, admin role checks, and disabled-by-default simulation pay-in intake. Browser-level checks remain necessary on the intended deployment environment.
