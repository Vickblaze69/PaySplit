# PaySplit Architecture & Design

## Architecture

- Python Flask application with SQLite persistence (`data/paysplit.db`) and JSON APIs under `/api`.
- Active pages: `templates/landing.html`, `templates/dashboard.html`, `templates/settings.html`, and `templates/admin.html`; frontend logic and styles live in `static/`.
- Money inputs and allocation calculation primitives use `Decimal` and integer kobo in `money.py`; percentage allocations round down. Several SQLite financial columns remain `REAL`, so persisted values still need an integer-kobo migration before production.
- Login uses hashed passwords and signed HTTP-only sessions. Private APIs require authentication by default. Demo fallback and demo-user seeding require explicit local-only environment flags.
- Plan execution is a clearly labelled simulation. It requires a plan-version hash and a current pay-cycle key; successful simulation records are idempotent per plan/cycle and write balanced ledger entries and a receipt.
- Admin overview, user directory, and user details are read-only and role-gated. Admin roles must be provisioned out of band.
- The local pay-in webhook is unsigned and disabled unless explicitly enabled for private local testing. It never triggers an automatic split.
- Production container uses Gunicorn, honors `PORT`, and exposes `/health`.

## Figma references and visual direction

- **Landing prototype:** [PaySplit public prototype](https://www.figma.com/proto/lvhOGOmnrBQYJDRNdbIP9D/PaySplit?node-id=6239-53804&t=2vZHOc5b75KWhATL-1&scaling=min-zoom&content-scaling=fixed&page-id=1%3A8&starting-point-node-id=6239%3A53804&show-proto-sidebar=1). The near-black canvas, lower-left blue/teal glow, bright-blue `#33A7F5` accent, large four-line white headline, store badges, and angled laptop visual are represented on the public landing page. The laptop crops are `static/figma-laptop-screen.webp` and `static/figma-laptop-base.webp`; on mobile, the separate base crop is hidden to avoid a duplicate floating edge.
- **Admin/user-detail reference:** [PaySplit design file, selected node 6649-8611](https://www.figma.com/design/lvhOGOmnrBQYJDRNdbIP9D/PaySplit?node-id=6649-8611&m=dev&t=A4KAgCZ7bdhr6FFW-1). The visible detail screen shows PaySplit navigation with Overview / Manage Users / Settings, a breadcrumb, profile/verification header, summary cards, and tabbed Transactions / Wallets / Profile & Verification. A responsive, read-only and role-gated implementation is available at `/admin`, `/admin/users`, and `/admin/users/<id>`.
- The user dashboard retains its separate preview, allocation, history, settings, and simulated ledger experience; admin views do not perform financial actions.

## Production boundary

Provider-backed KYC/BVN/NIN and liveness, dedicated collection accounts, signed/reconciled webhooks, bank transfers, failure/retry workers, managed financial persistence, admin audit logs, and compliance controls are not connected. Supabase Auth handles email signup OTP verification and password sign-in; recovery-link completion and production auth hardening still need review. See `PRD_ALIGNMENT.md` and `DEPLOY_PRODUCTION.md` before any deployment or provider integration.
