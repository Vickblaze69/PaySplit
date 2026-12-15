"""SQLite schema for PaySplit, with a one-time upgrade from the original layout.

Every money column is an INTEGER number of kobo (100 kobo = N1). The original
layout stored naira in REAL (floating point) columns; `migrate` copies those
rows into integer-kobo tables once, rounding each value to the nearest kobo.

The ledger tables are append-only: triggers refuse UPDATE and DELETE.
"""
from __future__ import annotations

import sqlite3

SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',
  email_verified INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  phone TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plans(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  salary_kobo INTEGER NOT NULL CHECK(salary_kobo > 0),
  savings_kobo INTEGER NOT NULL DEFAULT 0 CHECK(savings_kobo >= 0),
  savings_priority INTEGER NOT NULL DEFAULT 1 CHECK(savings_priority BETWEEN 1 AND 10),
  destination_name TEXT NOT NULL,
  destination_bps INTEGER NOT NULL DEFAULT 0 CHECK(destination_bps BETWEEN 0 AND 10000),
  destination_priority INTEGER NOT NULL DEFAULT 2 CHECK(destination_priority BETWEEN 1 AND 10),
  frequency TEXT NOT NULL DEFAULT 'Monthly',
  beneficiaries_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS payins(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  provider TEXT NOT NULL DEFAULT 'paystack',
  provider_event_id TEXT NOT NULL UNIQUE,
  reference TEXT NOT NULL UNIQUE,
  amount_kobo INTEGER NOT NULL CHECK(amount_kobo > 0),
  status TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'user',
  plan_id INTEGER,
  received_at TEXT NOT NULL,
  confirmed_at TEXT,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS transactions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  plan_id INTEGER,
  payin_id INTEGER UNIQUE,
  reference TEXT NOT NULL UNIQUE,
  trigger TEXT NOT NULL DEFAULT 'manual',
  cycle_key TEXT,
  plan_name TEXT NOT NULL,
  salary_kobo INTEGER NOT NULL,
  available_kobo INTEGER NOT NULL,
  total_allocated_kobo INTEGER NOT NULL CHECK(total_allocated_kobo >= 0),
  remaining_kobo INTEGER NOT NULL CHECK(remaining_kobo >= 0),
  breakdown_json TEXT NOT NULL,
  status TEXT NOT NULL,
  executed_at TEXT NOT NULL,
  CHECK(total_allocated_kobo + remaining_kobo = available_kobo),
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE SET NULL,
  FOREIGN KEY(payin_id) REFERENCES payins(id) ON DELETE RESTRICT
);
CREATE TABLE IF NOT EXISTS ledger_journals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  reference TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL,
  user_id INTEGER NOT NULL,
  transaction_id INTEGER,
  payin_id INTEGER,
  description TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger_postings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  journal_id INTEGER NOT NULL REFERENCES ledger_journals(id),
  account_code TEXT NOT NULL,
  account_type TEXT NOT NULL CHECK(account_type IN ('asset','liability')),
  direction TEXT NOT NULL CHECK(direction IN ('debit','credit')),
  amount_kobo INTEGER NOT NULL CHECK(amount_kobo > 0),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_postings_account ON ledger_postings(account_code);
CREATE INDEX IF NOT EXISTS idx_postings_journal ON ledger_postings(journal_id);
CREATE INDEX IF NOT EXISTS idx_journals_transaction ON ledger_journals(transaction_id);
CREATE TRIGGER IF NOT EXISTS ledger_journals_no_update BEFORE UPDATE ON ledger_journals
  BEGIN SELECT RAISE(ABORT, 'ledger journals are append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_journals_no_delete BEFORE DELETE ON ledger_journals
  BEGIN SELECT RAISE(ABORT, 'ledger journals are append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_postings_no_update BEFORE UPDATE ON ledger_postings
  BEGIN SELECT RAISE(ABORT, 'ledger postings are append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_postings_no_delete BEFORE DELETE ON ledger_postings
  BEGIN SELECT RAISE(ABORT, 'ledger postings are append-only'); END;
CREATE TABLE IF NOT EXISTS kyc_profiles(
  user_id INTEGER PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'Not started',
  provider TEXT,
  reference TEXT,
  id_type TEXT,
  id_last4 TEXT,
  id_encrypted TEXT,
  identity_passed INTEGER NOT NULL DEFAULT 0,
  liveness_attempts INTEGER NOT NULL DEFAULT 0 CHECK(liveness_attempts >= 0),
  message TEXT,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS collection_accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL UNIQUE,
  provider TEXT NOT NULL,
  provider_customer_code TEXT,
  account_number TEXT UNIQUE,
  account_name TEXT,
  bank_name TEXT,
  status TEXT NOT NULL DEFAULT 'Pending',
  message TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS wallets(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  target_kobo INTEGER CHECK(target_kobo IS NULL OR target_kobo > 0),
  created_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS beneficiaries(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'personal',
  bank_code TEXT NOT NULL,
  bank_name TEXT NOT NULL,
  account_number TEXT NOT NULL CHECK(length(account_number)=10),
  account_name TEXT NOT NULL,
  recipient_code TEXT NOT NULL,
  created_at TEXT NOT NULL,
  archived_at TEXT,
  UNIQUE(user_id,account_number),
  UNIQUE(id,user_id),
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS split_rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  destination_type TEXT NOT NULL CHECK(destination_type IN ('wallet','beneficiary')),
  wallet_id INTEGER,
  beneficiary_id INTEGER,
  method TEXT NOT NULL CHECK(method IN ('fixed','percentage')),
  amount_kobo INTEGER,
  percent_bps INTEGER,
  priority INTEGER NOT NULL CHECK(priority BETWEEN 1 AND 10),
  status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','active','paused')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY(wallet_id) REFERENCES wallets(id) ON DELETE RESTRICT,
  FOREIGN KEY(beneficiary_id) REFERENCES beneficiaries(id) ON DELETE RESTRICT,
  CHECK((destination_type='wallet' AND wallet_id IS NOT NULL AND beneficiary_id IS NULL) OR
        (destination_type='beneficiary' AND beneficiary_id IS NOT NULL AND wallet_id IS NULL)),
  CHECK((method='fixed' AND amount_kobo>0 AND percent_bps IS NULL) OR
        (method='percentage' AND percent_bps BETWEEN 1 AND 10000 AND amount_kobo IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_rule_wallet_once ON split_rules(user_id,wallet_id) WHERE wallet_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_rule_beneficiary_once ON split_rules(user_id,beneficiary_id) WHERE beneficiary_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rules_user_status_priority ON split_rules(user_id,status,priority,created_at);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  dedupe_key TEXT UNIQUE,
  read_at TEXT,
  created_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS setup_checklist(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  item_key TEXT NOT NULL,
  completed INTEGER NOT NULL DEFAULT 0,
  completed_at TEXT,
  UNIQUE(user_id,item_key),
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS receipts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  transaction_id INTEGER NOT NULL UNIQUE,
  receipt_number TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT
);
CREATE TABLE IF NOT EXISTS split_allocations(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  transaction_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  position INTEGER NOT NULL,
  rule_id TEXT NOT NULL,
  destination_type TEXT NOT NULL,
  destination_name TEXT NOT NULL,
  beneficiary_id INTEGER,
  requested_kobo INTEGER NOT NULL CHECK(requested_kobo>=0),
  available_kobo INTEGER NOT NULL CHECK(available_kobo>=0),
  allocated_kobo INTEGER NOT NULL CHECK(allocated_kobo>=0),
  status TEXT NOT NULL CHECK(status IN ('skipped','pending','successful','failed')),
  created_at TEXT NOT NULL,
  UNIQUE(transaction_id,position),
  UNIQUE(id,user_id),
  FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE RESTRICT,
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY(beneficiary_id,user_id) REFERENCES beneficiaries(id,user_id) ON DELETE RESTRICT
);
CREATE TABLE IF NOT EXISTS transfers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  allocation_id INTEGER NOT NULL,
  beneficiary_id INTEGER NOT NULL,
  provider TEXT NOT NULL DEFAULT 'paystack',
  attempt INTEGER NOT NULL DEFAULT 1 CHECK(attempt>=1),
  idempotency_key TEXT NOT NULL UNIQUE,
  amount_kobo INTEGER NOT NULL CHECK(amount_kobo>0),
  recipient_code TEXT,
  provider_transfer_code TEXT,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','retrying','success','failed','reversed')),
  failure_reason TEXT,
  request_count INTEGER NOT NULL DEFAULT 0 CHECK(request_count>=0),
  last_requested_at TEXT,
  settled_at TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(allocation_id,attempt),
  FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY(allocation_id,user_id) REFERENCES split_allocations(id,user_id) ON DELETE RESTRICT,
  FOREIGN KEY(beneficiary_id,user_id) REFERENCES beneficiaries(id,user_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_transfers_status ON transfers(status,created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_transfer_one_live ON transfers(allocation_id) WHERE status IN ('pending','retrying','success');
CREATE TABLE IF NOT EXISTS webhook_events(
  provider TEXT NOT NULL,
  event_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  received_at TEXT NOT NULL,
  PRIMARY KEY(provider,event_id)
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER,
  action TEXT NOT NULL,
  target TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id,created_at DESC);
"""


def _columns(db: sqlite3.Connection, table: str) -> dict[str, str]:
    return {r[1]: (r[2] or "").upper() for r in db.execute(f"PRAGMA table_info({table})")}


def _exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _kobo(expr: str) -> str:
    """SQL that turns a naira REAL column into whole kobo, rounding to the nearest kobo."""
    return f"CAST(ROUND(COALESCE({expr},0)*100) AS INTEGER)"


def run_script(db: sqlite3.Connection, script: str) -> None:
    """Run a multi-statement script statement by statement, so it stays inside the caller's transaction
    (sqlite3's executescript would commit first)."""
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                db.execute(buf)
            buf = ""
    if buf.strip():
        db.execute(buf)


def _upgrade_from_float_layout(db: sqlite3.Connection) -> None:
    """Move the original REAL-naira tables to integer kobo. The caller runs it inside one transaction."""
    import json

    for table in ("plans", "payins", "transactions", "wallets", "kyc_profiles", "collection_accounts", "notifications"):
        if _exists(db, table):
            db.execute(f"ALTER TABLE {table} RENAME TO legacy_{table}")
    for legacy in ("ledger_entries", "rules"):
        if _exists(db, legacy):
            db.execute(f"ALTER TABLE {legacy} RENAME TO legacy_{legacy}")
    for idx in ("idx_transactions_plan_cycle", "idx_transactions_payin", "idx_ledger_transaction", "idx_notifications_user"):
        db.execute(f"DROP INDEX IF EXISTS {idx}")
    run_script(db, SCHEMA)

    if _exists(db, "legacy_plans"):
        for r in db.execute("SELECT * FROM legacy_plans").fetchall():
            people = []
            for i, b in enumerate(json.loads(r["beneficiaries_json"] or "[]")):
                people.append({
                    "name": b.get("name", "Beneficiary"),
                    "amount_kobo": int(round(float(b.get("amount", 0)) * 100)),
                    "bank_name": b.get("bank_name", ""),
                    "account_number": b.get("account_number", ""),
                    "priority": min(10, 3 + i),
                })
            db.execute(
                "INSERT INTO plans(id,user_id,name,salary_kobo,savings_kobo,destination_name,destination_bps,frequency,beneficiaries_json,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (r["id"], r["user_id"], r["name"], max(1, int(round(r["salary"] * 100))), int(round(r["savings"] * 100)),
                 r["destination_name"], int(round(r["destination_percentage"] * 100)), r["frequency"],
                 json.dumps(people), r["created_at"], r["updated_at"]),
            )
    if _exists(db, "legacy_payins"):
        cols = _columns(db, "legacy_payins")
        plan = "plan_id" if "plan_id" in cols else "NULL"
        source = "source" if "source" in cols else "'user'"
        db.execute(
            f"INSERT INTO payins(id,user_id,provider,provider_event_id,reference,amount_kobo,status,source,plan_id,received_at)"
            f" SELECT id,user_id,'paystack',provider_event_id,reference,{_kobo('amount')},status,{source},{plan},received_at"
            f" FROM legacy_payins WHERE amount > 0"
        )
    if _exists(db, "legacy_transactions"):
        # Old runs were simulations (no confirmed money). They are kept for history, marked Simulated,
        # and left out of the ledger.
        cols = _columns(db, "legacy_transactions")
        payin = "payin_id" if "payin_id" in cols else "NULL"
        db.execute(
            f"INSERT INTO transactions(id,user_id,plan_id,payin_id,reference,trigger,cycle_key,plan_name,salary_kobo,available_kobo,total_allocated_kobo,remaining_kobo,breakdown_json,status,executed_at)"
            f" SELECT id,user_id,plan_id,{payin},'legacy:'||id,'manual',cycle_key,plan_name,{_kobo('salary')},"
            f" {_kobo('total_allocated')}+{_kobo('remaining_balance')},{_kobo('total_allocated')},{_kobo('remaining_balance')},"
            f" breakdown_json,CASE WHEN status IN ('Completed','Successful') AND {payin} IS NULL THEN 'Simulated' ELSE status END,executed_at"
            f" FROM legacy_transactions"
        )
    if _exists(db, "legacy_wallets"):
        db.execute(
            "INSERT INTO wallets(id,user_id,name,category,target_kobo,created_at)"
            " SELECT id,user_id,name,category,CASE WHEN target>0 THEN CAST(ROUND(target*100) AS INTEGER) END,created_at FROM legacy_wallets"
        )
    if _exists(db, "legacy_kyc_profiles"):
        db.execute(
            "INSERT INTO kyc_profiles(user_id,status,provider,reference,updated_at)"
            " SELECT user_id,CASE WHEN provider='simulation' THEN 'Not started' ELSE status END,provider,reference,updated_at FROM legacy_kyc_profiles"
        )
    if _exists(db, "legacy_notifications"):
        db.execute(
            "INSERT INTO notifications(id,user_id,kind,title,body,read_at,created_at)"
            " SELECT id,user_id,kind,title,body,read_at,created_at FROM legacy_notifications"
        )
    # Old collection accounts were made-up numbers ('99' + user id), not provider accounts: not carried over.
    for table in ("plans", "payins", "transactions", "wallets", "kyc_profiles", "notifications"):
        if _exists(db, f"legacy_{table}"):
            db.execute(f"DROP TABLE legacy_{table}")
    # receipts point at transactions by id; ids were preserved above.


def migrate(db: sqlite3.Connection) -> None:
    """Bring the database to SCHEMA_VERSION. The upgrade runs in a single transaction: it all lands or none of it."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return
    plans_cols = _columns(db, "plans") if _exists(db, "plans") else {}
    db.commit()
    previous = db.isolation_level
    db.isolation_level = None  # manage the transaction by hand
    db.execute("PRAGMA foreign_keys=OFF")
    # Keep other tables' foreign keys pointing at the table NAMES while tables are renamed and rebuilt.
    db.execute("PRAGMA legacy_alter_table=ON")
    try:
        db.execute("BEGIN IMMEDIATE")
        if "salary" in plans_cols and "salary_kobo" not in plans_cols:
            _upgrade_from_float_layout(db)
        else:
            run_script(db, SCHEMA)
        kyc_columns = _columns(db, "kyc_profiles")
        if "id_encrypted" not in kyc_columns:
            db.execute("ALTER TABLE kyc_profiles ADD COLUMN id_encrypted TEXT")
        if "liveness_attempts" not in kyc_columns:
            db.execute("ALTER TABLE kyc_profiles ADD COLUMN liveness_attempts INTEGER NOT NULL DEFAULT 0 CHECK(liveness_attempts >= 0)")
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        problems = db.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"Upgrade would leave broken references: {problems[:5]}")
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.execute("PRAGMA legacy_alter_table=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.isolation_level = previous
