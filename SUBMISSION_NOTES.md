# PaySplit Submission Notes

## Tool choices

**Language:** Python was retained from the submitted prototype because the existing calculation modules were already written and tested in Python. It also keeps the salary-allocation rules easy to read and validate on the server.

**Web framework:** Flask was chosen as a deliberately small web layer around the prototype. The product is a focused dashboard rather than a large multi-route application, so Flask keeps the API surface explicit and makes the container easy to deploy on a free host.

**Frontend:** The interface uses semantic HTML, modern CSS, and vanilla JavaScript. This avoids unnecessary build tooling while still providing a responsive dashboard, modal plan editor, visual allocation chart, preview flow, and history navigation.

**Persistence:** SQLite stores allocation plans and completed simulated transactions. It is appropriate for the assessment-sized product and keeps local setup simple. A production bank-connected version should move these tables to the managed database and add authenticated users.

**Sandbox / platform:** The project uses the Manus managed Webdev project for the live Preview process, route manifest, checkpointed source, and deployment contract. The local project process runs Gunicorn on port 3000, which matches the container and health-check setup.

**Testing:** Python `unittest` covers allocation math at the API boundary, rejection of over-budget plans, read-only preview behavior, and persistence after execution. The original command-line prototype tests remain green in the submitted ZIP.

## Product boundary

“Run this pay cycle” is a safe simulation for the practical project. It records the exact breakdown and completion state but does not move real money. Real transfers require a bank/payment provider, user authentication, encrypted credentials, and a scheduler with retries. The plan model already stores pay-cycle frequency so that integration can be added without redesigning the user flow.

## Reviewer walkthrough

1. Open Overview and review the seeded salary plan.
2. Select **Edit plan**, change salary, savings, destination percentage, or beneficiaries, and save.
3. Select **Preview next cycle** to inspect every movement and the remaining balance.
4. Confirm **Confirm & run** and then open **History** to see the completed transaction.
5. Try saving allocations above the salary to see the server-side validation error.
