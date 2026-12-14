# PaySplit Product Requirements (PRD-aligned)

## Product goal
PaySplit automatically routes a user's incoming salary from a dedicated collection account into savings wallets and beneficiary destinations according to rules the user defines. A confirmed pay-in starts the split; the user can also run an eligible split manually. The product must never debit an external bank account to fund a split.

## Authentication and access
Users must be able to sign up, sign in, sign out, manage their profile, change/reset a password, and verify their email through a real authentication provider and transactional email service. Sessions must use secure httpOnly cookies or short-lived tokens with refresh, password hashing where applicable, and login rate limiting.

Every resource is owned by a user. Server-side authorization is required on every wallet, beneficiary, rule, collection-account, KYC, split, transaction, receipt, and statement endpoint. KYC-unverified users may configure their account but cannot activate or run disbursements, receive funds, or move wallet funds. Admin access is a separate protected surface with its own sign-in, password-reset, profile settings, audit logs, and authorization checks.

## KYC and providers
Nigerian users must complete provider-backed BVN or NIN verification and a liveness check through a real sandbox integration. KYC states are `Not started`, `In progress`, `Pending review`, `Action required`, `Approved`, `Rejected`, and `Re-verification required`. Overall approval requires every mandatory check to pass.

The payment provider creates a dedicated virtual collection account per user. A sandbox pay-in credits that account and triggers a split. Provider credentials remain server-side secrets. Webhook signatures must be verified, and provider events must be idempotent and reconciled before retrying.

## Core product flows
Users can create savings wallets from the categories Savings, Emergency, Rent, Bills, Education, Travel, Investment, and Other, plus an optional custom target. Users can add beneficiaries, perform bank-account-name lookup where supported, and define one rule per wallet or beneficiary. A new rule for an existing destination edits that destination rather than creating a duplicate.

Rules support fixed amounts and percentages. Each rule has a priority; lower priority numbers run first, and ties go to the earlier-created rule. Percentages are calculated from the original confirmed pay-in amount and do not shrink as earlier rules run. If available funds are insufficient, the rule is skipped rather than partially paid, logged as insufficient funds, and later rules continue. Any unallocated remainder stays in the salary account.

The dashboard, split-rule builder, history, settings, wallet views, KYC flow, collection-account view, and admin surface should follow the provided Figma direction for the web build.

## Execution and ledger
Each confirmed pay-in has a unique per-user/pay-cycle execution key. A split can be `Pending`, `Successful`, `Partially Completed`, `Failed`, or `Completed`; individual transfers can also be pending, failed, or retried. Runs require a confirmed pay-in and an approved KYC state. Manual Run Now shows a review screen and only allocates funds not already allocated for that pay-in.

Use integer kobo or a decimal type everywhere, never binary floats in the financial domain. Round down allocation amounts so total debits never exceed available funds; the remainder stays in the salary account. Maintain an append-only, double-entry-style ledger for collection-account credits, salary-account movement, wallet credits, beneficiary transfers, fees, reversals, and refunds. Statements and receipts must reconcile to ledger totals.

Retries use an idempotency key and a unique constraint per user and pay cycle, with locking or a job queue. Delayed and failed provider events must not create duplicate transfers. Reversals and refunds create new ledger entries rather than rewriting history.

## Notifications and experience
Provide in-app and email notifications for successful splits, failed transfers, KYC updates, salary received, receipts, and monthly split summaries. Include sensible loading, empty, provider-unavailable, pending, and failed states. The interface must be keyboard accessible, responsive, and clear about whether an action is simulated, pending, successful, or blocked.

## Current assessment boundary
The current implementation is an assessment-safe simulation: it has exact kobo calculations, plan-version locking, duplicate-cycle protection, and persistent simulated history. Real provider authentication, KYC, virtual collection accounts, email delivery, admin authorization, and managed production persistence require configured sandbox credentials and are tracked explicitly in `PRD_ALIGNMENT.md`; no provider secret is committed to the repository.

## Deliverables
A public code repository with setup and approach documentation, a deployed live URL on a free host, a 3–5 minute demo video, and a required tool-choice write-up.
