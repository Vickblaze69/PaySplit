# PaySplit Submission Notes

## Tool choices

**Language:** Python was retained from the submitted prototype because the existing calculation modules were already written and tested in Python. It also keeps the salary-allocation rules easy to read and validate on the server.

**Web framework:** Flask was chosen as a deliberately small web layer around the prototype. The product is a focused dashboard rather than a large multi-route application, so Flask keeps the API surface explicit and makes the container easy to deploy on a free host.

**Frontend:** The interface uses semantic HTML, modern CSS, and vanilla JavaScript. This avoids unnecessary build tooling while still providing a responsive dashboard, modal plan editor, visual allocation chart, preview flow, and history navigation.

**Persistence:** SQLite stores users, plans, pay-ins, split runs and an append-only double-entry ledger, with all money in whole kobo. It keeps local setup simple; production should move to a managed database.

**Sandbox / platform:** The project uses the Manus managed Webdev project for the live Preview process, route manifest, checkpointed source, and deployment contract. The local project process runs Gunicorn on port 3000, which matches the container and health-check setup.

**Testing:** Python `unittest` covers the split engine, the ledger, KYC gating, Paystack webhooks and the Dojah and Paystack clients, using fakes so no keys or network are needed.

## Product boundary

Payments run in Paystack Test Mode and identity checks in the Dojah sandbox. A split runs only on a salary payment that Paystack has confirmed, and only for a verified user. Beneficiary amounts are recorded as awaiting payout; bank transfers to beneficiaries are not built yet.

## Reviewer walkthrough

1. Sign up and confirm the six-digit email code.
2. Open the KYC step and check the sandbox NIN 70123456789 (or BVN 22222222222), then take a selfie.
3. Once approved, the dashboard shows your Paystack test salary account.
4. Edit the plan: savings, a percentage destination and beneficiaries, each with a priority.
5. Fund the salary account with a Paystack test payment (or have an admin start one at `/admin/payins`).
6. The split runs on its own once the payment is confirmed. Open History to see what each rule got or why it was skipped, and download the CSV statement.
