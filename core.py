"""PaySplit business rules that sit between the HTTP routes and the database.

Nothing here talks to Flask. Money is always an int of kobo; naira floats are made
only at the API boundary (`naira`) so the existing screens keep working.

The flow for one salary payment:
  1. A payment provider confirms money arrived (webhook or callback, verified
     server-side) -> `confirm_payin` records it once and posts `salary_received`.
  2. If the user is verified (KYC Approved) and has a plan, `run_split` runs the
     split engine on that payment and posts one `split_allocation` journal.
     Each payment can be split once only (unique payin_id on transactions).
  3. Run Now (`/api/plans/<id>/execute`) splits the oldest confirmed payment that
     has not been split yet. With no such payment there is nothing to split.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Any, Optional

import ledger
from money import percentage_to_basis_points, to_cents
from split_engine import SplitRule, SplitRuleError, plan_split

KYC_STATUSES = ("Not started", "In progress", "Pending review", "Action required", "Approved", "Rejected", "Re-verification required")
FREQUENCIES = {"Weekly", "Biweekly", "Monthly"}
COLORS = {"savings": "#b7f36b", "destination": "#8b7cff", "beneficiary": "#f7b955"}
MAX_BENEFICIARIES = 25


class DomainError(ValueError):
    """A request PaySplit refuses. `status` is the HTTP status to answer with; the message is safe to show."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def naira(kobo: int) -> float:
    """kobo -> naira for JSON. Exact for any amount PaySplit handles (2 decimal places)."""
    return float(Decimal(int(kobo)) / 100)


def naira_text(kobo: int) -> str:
    sign = "-" if kobo < 0 else ""
    whole, part = divmod(abs(int(kobo)), 100)
    return f"{sign}{whole}.{part:02d}"


def money_label(kobo: int) -> str:
    whole, part = divmod(int(kobo), 100)
    return f"₦{whole:,}.{part:02d}"


def _priority(value: Any, default: int, what: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise DomainError(f"Priority for {what} must be a whole number from 1 to 10.")
    try:
        number = int(str(value).strip())
    except ValueError:
        raise DomainError(f"Priority for {what} must be a whole number from 1 to 10.")
    if not 1 <= number <= 10:
        raise DomainError(f"Priority for {what} must be from 1 (runs first) to 10 (runs last).")
    return number


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "item"


# ---------------------------------------------------------------- plans
def parse_plan(p: dict) -> dict:
    """Validate a plan request body and return it in kobo. Raises DomainError with a message for the form."""
    try:
        salary = to_cents(p.get("salary"), "Salary", allow_zero=False)
        bps = percentage_to_basis_points(p.get("destination_percentage", 0), "Destination percentage")
        savings = to_cents(p.get("savings", 0), "Savings")
    except ValueError as exc:
        raise DomainError(str(exc))
    destination = str(p.get("destination_name") or "Everyday account").strip() or "Everyday account"
    if len(destination) > 80:
        raise DomainError("Destination names must be 80 characters or fewer")
    name = str(p.get("name") or "My salary plan").strip()[:120] or "My salary plan"
    frequency = str(p.get("frequency") or "Monthly")
    if frequency not in FREQUENCIES:
        raise DomainError("Choose a valid pay-cycle frequency")
    people = p.get("beneficiaries") or []
    if not isinstance(people, list):
        raise DomainError("Beneficiaries must be a list")
    if len(people) > MAX_BENEFICIARIES:
        raise DomainError(f"A plan can have at most {MAX_BENEFICIARIES} beneficiaries")
    clean, seen = [], set()
    for i, x in enumerate(people):
        if not isinstance(x, dict):
            raise DomainError("Each beneficiary must be an object")
        person = str(x.get("name", "")).strip()[:80]
        if not person:
            raise DomainError("Every beneficiary needs a name")
        try:
            amount = to_cents(x.get("amount"), f"Amount for {person}", allow_zero=False)
        except ValueError as exc:
            raise DomainError(str(exc))
        bank = str(x.get("bank_name") or "").strip()[:60]
        account = str(x.get("account_number") or "").strip().replace(" ", "").replace("-", "")
        if account and (len(account) != 10 or not account.isascii() or not account.isdigit()):
            raise DomainError(f"Account number for {person} must be 10 digits")
        key = account or person.lower()
        if key in seen:
            raise DomainError(f"{person} appears twice. Each beneficiary can have one rule.")
        seen.add(key)
        clean.append({"name": person, "amount_kobo": amount, "bank_name": bank, "account_number": account,
                      "priority": _priority(x.get("priority"), min(10, 3 + i), person)})
    plan = {
        "name": name, "frequency": frequency, "salary_kobo": salary, "savings_kobo": savings,
        "savings_priority": _priority(p.get("savings_priority"), 1, "savings"),
        "destination_name": destination, "destination_bps": bps,
        "destination_priority": _priority(p.get("destination_priority"), 2, destination),
        "beneficiaries": clean,
    }
    # The expected salary must cover the plan. A real payment that is smaller is still split:
    # the engine funds rules in priority order and skips what does not fit (FR-19).
    try:
        split = plan_split(salary, plan_rules(plan))
    except SplitRuleError as exc:
        raise DomainError(str(exc))
    requested = sum(a.requested_kobo for a in split.allocations)
    if requested > salary:
        raise DomainError(f"Allocations exceed salary by {money_label(requested - salary)}")
    return plan


def plan_rules(plan: dict) -> list[SplitRule]:
    """Turn a stored plan into split-engine rules. Creation order: savings, destination, then beneficiaries."""
    rules = []
    if plan["savings_kobo"] > 0:
        rules.append(SplitRule("savings", "Savings", "savings", "savings", "fixed",
                               plan["savings_kobo"], plan["savings_priority"], 0))
    if plan["destination_bps"] > 0:
        rules.append(SplitRule("destination", plan["destination_name"], "destination", _slug(plan["destination_name"]),
                               "percentage", plan["destination_bps"], plan["destination_priority"], 1))
    for i, b in enumerate(plan["beneficiaries"]):
        rules.append(SplitRule(f"beneficiary:{i}", b["name"], "beneficiary", b["account_number"] or _slug(b["name"]),
                               "fixed", b["amount_kobo"], b["priority"], 2 + i))
    return rules


def rules_for_user(db: sqlite3.Connection, user_id: int, plan: dict) -> list[SplitRule]:
    """Use independently activated rules when present; retain legacy plan rules otherwise."""
    rows = db.execute(
        "SELECT r.*, w.name AS wallet_name, b.name AS beneficiary_name FROM split_rules r "
        "LEFT JOIN wallets w ON w.id=r.wallet_id LEFT JOIN beneficiaries b ON b.id=r.beneficiary_id "
        "WHERE r.user_id=? ORDER BY r.priority,r.created_at,r.id", (user_id,)
    ).fetchall()
    if not rows:
        return plan_rules(plan)
    rules = []
    for order, row in enumerate(r for r in rows if r["status"] == "active"):
        kind = row["destination_type"]
        destination_id = row["beneficiary_id"] if kind == "beneficiary" else row["wallet_id"]
        rules.append(SplitRule(
            rule_id=f"splitrule:{row['id']}", name=row["name"] or row["beneficiary_name"] or row["wallet_name"],
            destination_type=kind, destination_ref=f"{kind}:{destination_id}", method=row["method"],
            value=row["amount_kobo"] if row["method"] == "fixed" else row["percent_bps"],
            priority=row["priority"], created_order=order,
        ))
    return rules


def plan_version_for_user(db: sqlite3.Connection, user_id: int, plan_row: sqlite3.Row) -> str:
    """Hash the plan plus every active normalized rule for Run Now revalidation."""
    base = plan_view(plan_row)["plan_version"]
    rows = db.execute(
        "SELECT id,name,destination_type,wallet_id,beneficiary_id,method,amount_kobo,percent_bps,priority,status,updated_at "
        "FROM split_rules WHERE user_id=? ORDER BY priority,created_at,id", (user_id,)
    ).fetchall()
    rules = [dict(row) for row in rows]
    return sha256(json.dumps([base, rules], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def plan_from_row(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "frequency": row["frequency"],
        "salary_kobo": row["salary_kobo"], "savings_kobo": row["savings_kobo"], "savings_priority": row["savings_priority"],
        "destination_name": row["destination_name"], "destination_bps": row["destination_bps"],
        "destination_priority": row["destination_priority"], "beneficiaries": json.loads(row["beneficiaries_json"]),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def allocation_items(split) -> list[dict]:
    items = []
    for a in split.allocations:
        d = a.as_dict()
        d.update({"amount": naira(a.allocated_kobo), "amount_kobo": a.allocated_kobo,
                  "requested": naira(a.requested_kobo), "available": naira(a.available_kobo),
                  "color": COLORS.get(a.destination_type, "#cccccc")})
        items.append(d)
    return items


def plan_view(row: sqlite3.Row) -> dict:
    """A plan as the screens expect it, with the split it would make on the expected salary."""
    plan = plan_from_row(row)
    split = plan_split(plan["salary_kobo"], plan_rules(plan))
    dest = next((a for a in split.allocations if a.destination_type == "destination"), None)
    people_total = sum(b["amount_kobo"] for b in plan["beneficiaries"])
    out = {
        "id": plan["id"], "name": plan["name"], "frequency": plan["frequency"],
        "created_at": plan["created_at"], "updated_at": plan["updated_at"],
        "salary": naira(plan["salary_kobo"]), "salary_kobo": plan["salary_kobo"],
        "destination_name": plan["destination_name"], "destination_percentage": plan["destination_bps"] / 100,
        "destination_priority": plan["destination_priority"],
        "destination_amount": naira(dest.requested_kobo if dest else 0),
        "savings": naira(plan["savings_kobo"]), "savings_kobo": plan["savings_kobo"], "savings_priority": plan["savings_priority"],
        "beneficiaries": [{"name": b["name"], "amount": naira(b["amount_kobo"]), "amount_kobo": b["amount_kobo"],
                           "bank_name": b["bank_name"], "account_number": b["account_number"], "priority": b["priority"]}
                          for b in plan["beneficiaries"]],
        "beneficiary_total": naira(people_total),
        "total_allocated": naira(split.total_allocated_kobo), "total_allocated_kobo": split.total_allocated_kobo,
        "remaining_balance": naira(split.remainder_kobo), "remaining_kobo": split.remainder_kobo,
        "allocation_percent": round(split.total_allocated_kobo / plan["salary_kobo"] * 100, 1),
        "items": allocation_items(split),
    }
    fields = {k: plan[k] for k in ("id", "name", "frequency", "salary_kobo", "savings_kobo", "savings_priority",
                                   "destination_name", "destination_bps", "destination_priority", "beneficiaries", "updated_at")}
    out["plan_version"] = sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return out


def save_plan(db: sqlite3.Connection, user_id: int, body: dict, plan_id: Optional[int] = None) -> int:
    plan = parse_plan(body)
    ts = now_iso()
    values = (plan["name"], plan["salary_kobo"], plan["savings_kobo"], plan["savings_priority"], plan["destination_name"],
              plan["destination_bps"], plan["destination_priority"], plan["frequency"], json.dumps(plan["beneficiaries"]))
    if plan_id is None:
        return db.execute(
            "INSERT INTO plans(name,salary_kobo,savings_kobo,savings_priority,destination_name,destination_bps,destination_priority,"
            "frequency,beneficiaries_json,user_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            values + (user_id, ts, ts)).lastrowid
    db.execute(
        "UPDATE plans SET name=?,salary_kobo=?,savings_kobo=?,savings_priority=?,destination_name=?,destination_bps=?,"
        "destination_priority=?,frequency=?,beneficiaries_json=?,updated_at=? WHERE id=? AND user_id=?",
        values + (ts, plan_id, user_id))
    return plan_id


# ---------------------------------------------------------------- KYC and the salary account
def kyc_status(db: sqlite3.Connection, user_id: int) -> str:
    row = db.execute("SELECT status FROM kyc_profiles WHERE user_id=?", (user_id,)).fetchone()
    return row["status"] if row else "Not started"


def require_verified(db: sqlite3.Connection, user_id: int, action: str) -> None:
    """The backend KYC gate (FR-06). Screens hide these actions too, but this is what enforces it."""
    if kyc_status(db, user_id) != "Approved":
        raise DomainError(f"Verify your identity before you {action}.", 403)


def set_kyc(db: sqlite3.Connection, user_id: int, **fields: Any) -> None:
    if "status" in fields and fields["status"] not in KYC_STATUSES:
        raise ValueError(f"Unknown KYC status {fields['status']!r}")
    fields["updated_at"] = now_iso()
    db.execute("INSERT OR IGNORE INTO kyc_profiles(user_id,updated_at) VALUES(?,?)", (user_id, fields["updated_at"]))
    cols = ",".join(f"{k}=?" for k in fields)
    db.execute(f"UPDATE kyc_profiles SET {cols} WHERE user_id=?", (*fields.values(), user_id))


def salary_account_row(db: sqlite3.Connection, user_id: int) -> Optional[sqlite3.Row]:
    return db.execute("SELECT * FROM collection_accounts WHERE user_id=?", (user_id,)).fetchone()


def save_salary_account(db: sqlite3.Connection, user_id: int, provider: str, result) -> None:
    ts = now_iso()
    db.execute("INSERT OR IGNORE INTO collection_accounts(user_id,provider,status,created_at) VALUES(?,?,?,?)",
               (user_id, provider, "Pending", ts))
    db.execute(
        "UPDATE collection_accounts SET provider=?,provider_customer_code=COALESCE(?,provider_customer_code),"
        "account_number=COALESCE(?,account_number),account_name=COALESCE(?,account_name),bank_name=COALESCE(?,bank_name),"
        "status=?,message=? WHERE user_id=?",
        (provider, result.customer_code, result.account_number, result.account_name, result.bank_name,
         result.status, result.message or None, user_id))


# ---------------------------------------------------------------- notifications
def notify(db: sqlite3.Connection, user_id: int, kind: str, title: str, body: str, dedupe_key: Optional[str] = None) -> None:
    db.execute("INSERT OR IGNORE INTO notifications(user_id,kind,title,body,dedupe_key,created_at) VALUES(?,?,?,?,?,?)",
               (user_id, kind, title, body, dedupe_key, now_iso()))


# ---------------------------------------------------------------- pay-ins and splits
def confirm_payin(db: sqlite3.Connection, payin: sqlite3.Row, verified: dict) -> dict:
    """Record a payment the provider has confirmed, exactly once, then split it if the user is ready.

    `verified` is the provider's own answer for this reference (never the webhook body).
    """
    if str(verified.get("reference") or "") != payin["reference"]:
        raise DomainError("Payment reference does not match.")
    if verified.get("status") != "success":
        raise DomainError("The payment provider has not confirmed this payment.", 409)
    if verified.get("currency") != "NGN":
        raise DomainError("Payment currency does not match.")
    if verified.get("amount") != payin["amount_kobo"]:
        raise DomainError("Payment amount does not match.")
    user = db.execute("SELECT * FROM users WHERE id=?", (payin["user_id"],)).fetchone()
    if not user:
        raise DomainError("Payment user does not exist.", 404)
    customer = verified.get("customer") or {}
    if payin["source"] != "transfer" and str(customer.get("email") or "").lower() != user["email"].lower():
        raise DomainError("Payment customer does not match.")

    if payin["status"] == "Confirmed":
        done = db.execute("SELECT id FROM transactions WHERE payin_id=?", (payin["id"],)).fetchone()
        return {"duplicate": True, "transaction_id": done["id"] if done else None}
    if payin["status"] != "Pending":
        raise DomainError("This payment is not pending.", 409)
    ts = now_iso()
    changed = db.execute("UPDATE payins SET status='Confirmed',confirmed_at=? WHERE id=? AND status='Pending'", (ts, payin["id"]))
    if changed.rowcount != 1:
        return {"duplicate": True}
    return _after_confirmed(db, user, payin["id"], ts)


def record_confirmed_payin(db: sqlite3.Connection, *, user_id: int, provider: str, event_id: str, reference: str,
                           amount_kobo: int, source: str, plan_id: Optional[int] = None) -> dict:
    """A payment that arrives already confirmed (a transfer into the salary account, or the local
    simulation). The unique event id makes a replay a no-op."""
    ts = now_iso()
    try:
        pid = db.execute(
            "INSERT INTO payins(user_id,provider,provider_event_id,reference,amount_kobo,status,source,plan_id,received_at,confirmed_at)"
            " VALUES(?,?,?,?,?,'Confirmed',?,?,?,?)",
            (user_id, provider, event_id, reference, amount_kobo, source, plan_id, ts, ts)).lastrowid
    except sqlite3.IntegrityError:
        return {"duplicate": True}
    user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _after_confirmed(db, user, pid, ts)


def _after_confirmed(db: sqlite3.Connection, user: sqlite3.Row, payin_id: int, ts: str) -> dict:
    payin = db.execute("SELECT * FROM payins WHERE id=?", (payin_id,)).fetchone()
    amount = payin["amount_kobo"]
    ledger.post_journal(
        db, reference=f"salary_received:payin:{payin_id}", kind="salary_received", user_id=user["id"], payin_id=payin_id,
        description=f"Salary payment {payin['reference']} received", created_at=ts,
        postings=ledger.transfer(ledger.SETTLEMENT, ledger.salary_account(user["id"]), amount),
        metadata={"provider": payin["provider"], "reference": payin["reference"], "source": payin["source"]})
    notify(db, user["id"], "payin", "Salary received", f"{money_label(amount)} arrived in your salary account.", f"payin:{payin_id}")

    plan = None
    if payin["plan_id"] is not None:
        plan = db.execute("SELECT * FROM plans WHERE id=? AND user_id=?", (payin["plan_id"], user["id"])).fetchone()
    if plan is None:
        plan = automatic_plan(db, user["id"])
    if plan is None:
        return {"duplicate": False, "split": False, "reason": "no_plan"}
    if kyc_status(db, user["id"]) != "Approved":
        notify(db, user["id"], "split", "Split waiting for verification",
               "Your salary is safe in your salary account. Finish identity verification, then use Run Now to split it.",
               f"split-wait:{payin_id}")
        return {"duplicate": False, "split": False, "reason": "kyc_not_approved"}
    result = run_split(db, user["id"], plan, payin_id, trigger="automatic")
    return {"duplicate": False, "split": True, **result}


def automatic_plan(db: sqlite3.Connection, user_id: int) -> Optional[sqlite3.Row]:
    """The plan a salary payment with no plan attached is split with: the one saved most recently.
    The plan list marks the same plan, so the screen and the automatic split always agree."""
    return db.execute("SELECT * FROM plans WHERE user_id=? ORDER BY updated_at DESC, id DESC LIMIT 1", (user_id,)).fetchone()


def next_unsplit_payin(db: sqlite3.Connection, user_id: int) -> Optional[sqlite3.Row]:
    return db.execute(
        "SELECT p.* FROM payins p LEFT JOIN transactions t ON t.payin_id=p.id"
        " WHERE p.user_id=? AND p.status='Confirmed' AND t.id IS NULL ORDER BY p.confirmed_at, p.id LIMIT 1",
        (user_id,)).fetchone()


def run_split(db: sqlite3.Connection, user_id: int, plan_row: sqlite3.Row, payin_id: int, trigger: str) -> dict:
    """Split one confirmed payment with the plan's rules. Runs inside the caller's transaction.

    A payment can be split once: transactions.payin_id is UNIQUE and the journal reference is
    derived from the payment, so a second attempt fails instead of moving money twice.
    """
    payin = db.execute("SELECT * FROM payins WHERE id=? AND user_id=?", (payin_id, user_id)).fetchone()
    if not payin or payin["status"] != "Confirmed":
        raise DomainError("That salary payment is not confirmed.", 409)
    if db.execute("SELECT 1 FROM transactions WHERE payin_id=?", (payin_id,)).fetchone():
        raise DomainError("This salary payment has already been split.", 409)
    plan = plan_from_row(plan_row)
    salary = payin["amount_kobo"]
    # Only money still sitting in the salary account can be allocated.
    available = min(salary, max(0, ledger.balance(db, ledger.salary_account(user_id))))
    try:
        active_rules = rules_for_user(db, user_id, plan)
        split = plan_split(salary, active_rules, available)
    except SplitRuleError as exc:
        raise DomainError(str(exc))
    items = allocation_items(split)
    tracked_transfers = any(a.destination_type == "beneficiary" and a.outcome == "allocated" and a.rule_id.startswith("splitrule:")
                            for a in split.allocations)
    for item in items:
        if item["kind"] == "beneficiary" and item["outcome"] == "allocated":
            item["payout_status"] = "Pending" if item["rule_id"].startswith("splitrule:") else "Awaiting payout"
    ts = now_iso()
    try:
        tid = db.execute(
            "INSERT INTO transactions(user_id,plan_id,payin_id,reference,trigger,cycle_key,plan_name,salary_kobo,available_kobo,"
            "total_allocated_kobo,remaining_kobo,breakdown_json,status,executed_at) VALUES(?,?,?,?,?,NULL,?,?,?,?,?,?,?,?)",
            (user_id, plan["id"], payin_id, f"split:payin:{payin_id}", trigger, plan["name"], salary, split.available_kobo,
             split.total_allocated_kobo, split.remainder_kobo, json.dumps(items), "Pending" if tracked_transfers else split.status, ts)).lastrowid
    except sqlite3.IntegrityError:
        raise DomainError("This salary payment has already been split.", 409)

    # Durable allocation snapshots preserve a run's original destinations and amounts.
    for a in split.allocations:
        beneficiary_id = None
        if a.destination_type == "beneficiary" and a.rule_id.startswith("splitrule:"):
            try: beneficiary_id = int(a.destination_ref.split(":", 1)[1])
            except (IndexError, ValueError): beneficiary_id = None
        allocation_status = "skipped" if a.outcome == "skipped" else ("pending" if a.destination_type == "beneficiary" else "successful")
        alloc_id = db.execute(
            "INSERT INTO split_allocations(transaction_id,user_id,position,rule_id,destination_type,destination_name,beneficiary_id,"
            "requested_kobo,available_kobo,allocated_kobo,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid,user_id,a.position,a.rule_id,a.destination_type,a.name,beneficiary_id,a.requested_kobo,a.available_kobo,
             a.allocated_kobo,allocation_status,ts)).lastrowid
        if beneficiary_id is not None and a.outcome == "allocated":
            beneficiary = db.execute("SELECT recipient_code FROM beneficiaries WHERE id=? AND user_id=? AND archived_at IS NULL",
                                      (beneficiary_id,user_id)).fetchone()
            if not beneficiary:
                raise DomainError("An active split rule refers to an unavailable beneficiary.",409)
            item = next((x for x in items if x["rule_id"] == a.rule_id), None)
            if item is not None: item["payout_status"] = "Pending"
            db.execute(
                "INSERT INTO transfers(user_id,allocation_id,beneficiary_id,provider,attempt,idempotency_key,amount_kobo,recipient_code,status,created_at)"
                " VALUES(?,?,?,'paystack',1,?,?,?,'pending',?)",
                (user_id,alloc_id,beneficiary_id,"ps_"+secrets.token_hex(16),a.allocated_kobo,beneficiary["recipient_code"],ts))
    db.execute("UPDATE transactions SET breakdown_json=? WHERE id=?",(json.dumps(items),tid))

    postings: list[ledger.Posting] = []
    for a in split.allocations:
        if a.outcome != "allocated":
            continue
        if a.destination_type == "savings":
            account = ledger.savings_account(user_id)
        elif a.destination_type == "beneficiary":
            account = ledger.clearing_account(user_id)
        else:
            account = ledger.pot_account(user_id, a.name)
        postings.append(ledger.Posting(account, "credit", a.allocated_kobo))
    if postings:
        postings.insert(0, ledger.Posting(ledger.salary_account(user_id), "debit", split.total_allocated_kobo))
        ledger.post_journal(
            db, reference=f"split_allocation:payin:{payin_id}", kind="split_allocation", user_id=user_id, transaction_id=tid,
            payin_id=payin_id, description=f"{plan['name']} split of salary payment {payin['reference']}", created_at=ts,
            postings=postings, metadata={"plan_id": plan["id"], "trigger": trigger})
    receipt = f"PS-{ts[:10].replace('-', '')}-{tid:06d}"
    db.execute("INSERT INTO receipts(user_id,transaction_id,receipt_number,created_at) VALUES(?,?,?,?)", (user_id, tid, receipt, ts))
    skipped = [i["label"] for i in items if i["outcome"] == "skipped"]
    body = f"{plan['name']}: {money_label(split.total_allocated_kobo)} allocated, {money_label(split.remainder_kobo)} left in your salary account."
    if skipped:
        body += " Skipped for insufficient funds: " + ", ".join(skipped) + "."
    notify(db, user_id, "split", f"Salary split {split.status.lower()}", body, f"split:{tid}")
    return {"transaction_id": tid, "status": split.status, "receipt_number": receipt}


def transaction_view(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"], "plan_id": r["plan_id"], "payin_id": r["payin_id"], "reference": r["reference"], "trigger": r["trigger"],
        "plan_name": r["plan_name"], "salary": naira(r["salary_kobo"]), "salary_kobo": r["salary_kobo"],
        "available": naira(r["available_kobo"]), "available_kobo": r["available_kobo"],
        "total_allocated": naira(r["total_allocated_kobo"]), "total_allocated_kobo": r["total_allocated_kobo"],
        "remaining_balance": naira(r["remaining_kobo"]), "remaining_kobo": r["remaining_kobo"],
        "breakdown": json.loads(r["breakdown_json"]), "status": r["status"], "executed_at": r["executed_at"],
    }


ACCOUNT_LABELS = {"salary": "Salary account", "savings": "Savings", "transfer_clearing": "Awaiting beneficiary payout"}


def account_label(code: str) -> str:
    parts = code.split(":")
    if code == ledger.SETTLEMENT:
        return "Paystack settlement"
    if len(parts) >= 3 and parts[2] == "pot":
        return "Pot: " + ":".join(parts[3:]).replace("-", " ")
    return ACCOUNT_LABELS.get(parts[-1], code)


def balances_view(db: sqlite3.Connection, user_id: int) -> dict:
    raw = ledger.user_balances(db, user_id)
    raw.setdefault(ledger.salary_account(user_id), 0)
    accounts = [{"account": code, "label": account_label(code), "balance": naira(kobo), "balance_kobo": kobo}
                for code, kobo in sorted(raw.items())]
    return {"accounts": accounts, "total": naira(sum(raw.values())), "total_kobo": sum(raw.values()),
            "salary_available": naira(raw[ledger.salary_account(user_id)]),
            "salary_available_kobo": raw[ledger.salary_account(user_id)]}
