# PaySplit production deployment

## Current package boundary

This package is container-ready and runs behind Gunicorn. It includes `/health`, HTTP-only sessions, ownership checks, exact kobo calculations, idempotent execution, and safe simulation adapters. Paystack runs in Test Mode only (the app refuses live keys) and Dojah in its sandbox. It must not be connected to real money rails until a managed database, queue, rate limiting, beneficiary payouts and monitoring are in place.

## Required environment

Copy `.env.example` into the hosting provider's secret/environment settings. Set a long random `PAYSplit_SECRET_KEY`, `PAYSplit_REQUIRE_AUTH=1`, and `PAYSplit_COOKIE_SECURE=1` behind HTTPS. Keep `PAYSplit_ALLOW_SIMULATION_WEBHOOK=0` and leave `PAYSplit_SIMULATION_TOKEN` empty; the bundled unsigned simulation endpoint must not be exposed publicly. Set `DOJAH_APP_ID`, `DOJAH_SECRET_KEY`, `PAYSTACK_SECRET_KEY` (and `PAYSTACK_WEBHOOK_SECRET` if used) as secrets, and point the Paystack webhook at `/api/paystack/webhook`. Never commit `.env` or provider credentials.

## Container

```bash
docker build -t paysplit:production .
docker run --rm -p 3000:3000 --env-file .env paysplit:production
curl http://localhost:3000/health
```

The container runs as a non-root `paysplit` user. Configure the platform health check to `GET /health` and pass its assigned `PORT` environment variable. Set `WEB_CONCURRENCY` and `WEB_TIMEOUT` according to the host's CPU and request limits.

## Persistence and scaling

The included SQLite database is suitable for local evaluation only. Before a public production deployment, migrate the schema and financial writes to a managed transactional database, configure automated backups, and use a worker/queue for provider transfers and retries. Do not place SQLite on an ephemeral container filesystem or run multiple replicas against one local SQLite file.

## Final launch checklist

- Configure a managed database and run migrations from an empty production database.
- Configure provider-backed authentication and password recovery.
- Configure KYC/BVN/NIN and liveness provider credentials.
- Configure payment/virtual-account and transfer provider credentials.
- Verify webhook signatures, timestamps, replay protection, and event idempotency.
- Configure transactional email and delivery retries.
- Configure TLS, a custom domain, rate limiting, logs, alerts, backups, and audit retention.
- Run the test suite and a provider sandbox smoke test before enabling real transfers.
