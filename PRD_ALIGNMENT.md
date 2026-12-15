# PaySplit PRD alignment

Status of this build against the PRD. "Done" means built and covered by tests; "Partial" says what is missing.

| Requirement | Status | Notes |
|---|---|---|
| Sign up, email code, login, password reset (Supabase) | Done | Password change now re-checks the current password with Supabase. |
| KYC gate on the backend (FR-06) | Done | Splits, the salary account and pay-ins refuse users who are not Approved. |
| NIN/BVN lookup and liveness (Dojah) | Done (sandbox) | Two steps. The identifier is AES-256-GCM encrypted at rest; only type and last four digits are exposed. Five failed selfie attempts move the case to manual review. Not yet smoke-tested with real sandbox keys. |
| Dedicated salary account after KYC (FR-07) | Done (test mode) | Paystack dedicated account, created after approval or from the checklist. |
| Split rules with priority 1-10 (FR-14, FR-15) | Done | Ties run in creation order. One rule per destination. |
| Percentages of the confirmed salary, round down (FR-19) | Done | Whole kobo everywhere. |
| Full-or-skip with "Skipped - Insufficient Funds" | Done | Shows requested and available amounts. |
| Run Now only on unsplit confirmed salary (FR-18) | Done | Bound to one payment; a second run of the same payment is refused. |
| Statuses Successful / Partially Completed / Failed | Done | |
| Immutable double-entry ledger, derived balances (FR-27) | Done | Database triggers block edits and deletes on ledger rows. |
| Idempotency (FR-28) | Done | Webhook events, pay-ins, journals and split runs each have unique keys. |
| Paystack webhook signature and verification | Done | Payment is re-verified with Paystack before it counts. |
| CSV statements (FR-22) | Done | `/api/statements.csv?month=YYYY-MM`; cells are protected against spreadsheet formulas. |
| Admin test pay-in only for eligible users (FR-30, FR-32) | Done | Requires Approved KYC and an Active salary account; actions are written to an audit log. |
| Saved beneficiaries and rules | Done (API) | Verified Paystack bank/account resolution, recipient creation, masked list responses, CRUD and activation/pause lifecycle. Active rules participate in previews and invalidate stale confirmations. |
| Beneficiary payouts | Done (test mode) | Durable transfer records, Paystack reference reconciliation, signed webhook outcomes, balanced success/refund/reversal journals, bounded authenticated sweep, and user/KYC/funds guarded retry. Sandbox smoke test remains. |
| OpenAPI document | Not started | |
| Production hosting | Not started | SQLite is local only. See `DEPLOY_PRODUCTION.md`. |
