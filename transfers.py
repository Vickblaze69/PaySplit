"""Durable beneficiary transfer execution and reconciliation helpers.

Provider requests are never blindly repeated: after a request has been attempted,
all subsequent processing first queries Paystack by the same stable reference.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import ledger

TERMINAL = {"success", "failed", "reversed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _settle(db: sqlite3.Connection, row: sqlite3.Row, outcome: str, *, reason: str = "", code: str | None = None) -> str:
    current = db.execute("SELECT * FROM transfers WHERE id=?", (row["id"],)).fetchone()
    old = current["status"]
    if old in TERMINAL and not (outcome == "reversed" and old == "success"):
        return old
    uid, tid, amount = current["user_id"], current["allocation_id"], current["amount_kobo"]
    ts = _now()
    if outcome == "success" and old != "success":
        ledger.post_journal(db, reference=f"beneficiary_payout:transfer:{current['id']}", kind="beneficiary_payout",
            user_id=uid, transaction_id=db.execute("SELECT transaction_id FROM split_allocations WHERE id=?", (tid,)).fetchone()[0],
            description="Paystack beneficiary transfer confirmed", created_at=ts,
            postings=[ledger.Posting(ledger.clearing_account(uid), "debit", amount),
                      ledger.Posting(ledger.SETTLEMENT, "credit", amount)],
            metadata={"provider_reference": current["idempotency_key"]})
        state, alloc_state = "success", "successful"
    elif outcome == "reversed" and old == "success":
        ledger.post_journal(db, reference=f"beneficiary_reversal:transfer:{current['id']}", kind="beneficiary_reversal",
            user_id=uid, transaction_id=db.execute("SELECT transaction_id FROM split_allocations WHERE id=?", (tid,)).fetchone()[0],
            description="Paystack reversed a beneficiary transfer", created_at=ts,
            postings=[ledger.Posting(ledger.SETTLEMENT, "debit", amount),
                      ledger.Posting(ledger.clearing_account(uid), "credit", amount)],
            metadata={"provider_reference": current["idempotency_key"]})
        state, alloc_state = "reversed", "failed"
    elif outcome == "failed" and old not in TERMINAL:
        txid = db.execute("SELECT transaction_id FROM split_allocations WHERE id=?", (tid,)).fetchone()[0]
        ledger.post_journal(db, reference=f"beneficiary_refund:transfer:{current['id']}", kind="beneficiary_refund",
            user_id=uid, transaction_id=txid, description="Return failed payout allocation to salary balance", created_at=ts,
            postings=[ledger.Posting(ledger.clearing_account(uid), "debit", amount),
                      ledger.Posting(ledger.salary_account(uid), "credit", amount)],
            metadata={"provider_reference": current["idempotency_key"]})
        state, alloc_state = "failed", "failed"
    else:
        return old
    db.execute("UPDATE transfers SET status=?,failure_reason=?,provider_transfer_code=COALESCE(?,provider_transfer_code),settled_at=? WHERE id=?",
               (state, reason[:400] or None, code, ts, current["id"]))
    db.execute("UPDATE split_allocations SET status=? WHERE id=?", (alloc_state, tid))
    alloc = db.execute("SELECT transaction_id,position FROM split_allocations WHERE id=?", (tid,)).fetchone()
    tx = db.execute("SELECT * FROM transactions WHERE id=?", (alloc["transaction_id"],)).fetchone()
    items = json.loads(tx["breakdown_json"])
    transfer_for_allocation = db.execute("SELECT status FROM transfers WHERE allocation_id=? ORDER BY attempt DESC LIMIT 1", (tid,)).fetchone()
    for item in items:
        if item.get("rule_id") == current["id"] or item.get("position") == alloc["position"]:
            item["payout_status"] = state.title()
    statuses = [r[0] for r in db.execute("SELECT status FROM split_allocations WHERE transaction_id=?", (tx["id"],)).fetchall()]
    if any(s == "pending" for s in statuses): tx_status = "Pending"
    elif any(s == "failed" for s in statuses): tx_status = "Partially Completed" if any(s == "successful" for s in statuses) else "Failed"
    elif any(s == "reversed" for s in statuses): tx_status = "Partially Completed"
    else: tx_status = "Successful"
    db.execute("UPDATE transactions SET status=?,breakdown_json=? WHERE id=?", (tx_status, json.dumps(items), tx["id"]))
    return state


def process(db: sqlite3.Connection, transfer_id: int, payments) -> dict:
    row = db.execute("SELECT * FROM transfers WHERE id=?", (transfer_id,)).fetchone()
    if not row:
        return {"id": transfer_id, "status": "not_found"}
    if row["status"] in TERMINAL:
        return {"id": transfer_id, "status": row["status"], "unchanged": True}
    previous = row["request_count"]
    # Persist intent before the network call. On a timeout, a later sweep must verify, not resubmit.
    claimed = db.execute("UPDATE transfers SET status='retrying',request_count=request_count+1,last_requested_at=? "
        "WHERE id=? AND request_count=? AND status IN ('pending','retrying')", (_now(), transfer_id, previous)).rowcount
    if claimed != 1:
        db.rollback()
        latest = db.execute("SELECT status FROM transfers WHERE id=?", (transfer_id,)).fetchone()
        return {"id": transfer_id, "status": latest[0] if latest else "not_found", "claimed": False}
    db.commit()
    if previous:
        lookup = payments.get_transfer(row["idempotency_key"])
        if lookup.get("found") is True:
            outcome = lookup.get("status", "pending")
            state = _settle(db, row, outcome, reason=lookup.get("reason", ""), code=lookup.get("transfer_code"))
            return {"id": transfer_id, "status": state, "reconciled": True}
        if lookup.get("found") is not False:
            db.execute("UPDATE transfers SET failure_reason=? WHERE id=? AND status='retrying'", (str(lookup.get("reason") or "Provider outcome is still unknown.")[:400], transfer_id))
            return {"id": transfer_id, "status": "retrying", "reconciled": False}
    if previous:
        # Paystack has positively established that no transfer exists under this unique reference.
        pass
    result = payments.transfer(amount_kobo=row["amount_kobo"], recipient_code=row["recipient_code"],
        idempotency_key=row["idempotency_key"], reason=f"PaySplit allocation {row['allocation_id']}")
    outcome = result.get("outcome", "uncertain")
    if outcome == "uncertain":
        db.execute("UPDATE transfers SET failure_reason=? WHERE id=? AND status='retrying'", (str(result.get("reason") or "Transfer result is unknown; reconcile before retrying.")[:400], transfer_id))
        return {"id": transfer_id, "status": "retrying", "reconciled": False}
    if outcome == "pending":
        db.execute("UPDATE transfers SET status='pending',failure_reason=NULL,provider_transfer_code=COALESCE(?,provider_transfer_code) WHERE id=? AND status='retrying'",
                   (result.get("transfer_code"), transfer_id))
        return {"id": transfer_id, "status": "pending"}
    state = _settle(db, row, outcome, reason=result.get("reason", ""), code=result.get("transfer_code"))
    return {"id": transfer_id, "status": state}


def create_retry(db: sqlite3.Connection, user_id: int, transfer_id: int) -> int:
    row = db.execute("SELECT t.*,a.transaction_id FROM transfers t JOIN split_allocations a ON a.id=t.allocation_id "
        "WHERE t.id=? AND t.user_id=? AND NOT EXISTS(SELECT 1 FROM transfers newer WHERE newer.allocation_id=t.allocation_id AND newer.attempt>t.attempt)",
        (transfer_id,user_id)).fetchone()
    if not row:
        raise ValueError("Transfer not found.")
    if row["status"] not in {"failed", "reversed"}:
        raise ValueError("Only failed or reversed transfers can be retried.")
    if db.execute("SELECT 1 FROM transfers WHERE allocation_id=? AND status IN ('pending','retrying','success')", (row["allocation_id"],)).fetchone():
        raise ValueError("This allocation already has an active or successful transfer.")
    source_balance = ledger.balance(db, ledger.clearing_account(user_id) if row["status"] == "reversed" else ledger.salary_account(user_id))
    if source_balance < row["amount_kobo"]:
        raise ValueError("Your available balance is too low to retry this payout.")
    ts = _now()
    cur = db.execute("INSERT INTO transfers(user_id,allocation_id,beneficiary_id,provider,attempt,idempotency_key,amount_kobo,recipient_code,status,created_at) VALUES(?,?,?,'paystack',?,?,?,?,'pending',?)",
        (user_id,row["allocation_id"],row["beneficiary_id"],row["attempt"]+1,"ps_"+__import__("secrets").token_hex(16),row["amount_kobo"],row["recipient_code"],ts))
    db.execute("UPDATE split_allocations SET status='pending' WHERE id=?", (row["allocation_id"],))
    tx = db.execute("SELECT * FROM transactions WHERE id=?", (row["transaction_id"],)).fetchone()
    items = json.loads(tx["breakdown_json"])
    for item in items:
        if item.get("position") == db.execute("SELECT position FROM split_allocations WHERE id=?", (row["allocation_id"],)).fetchone()[0]: item["payout_status"]="Pending"
    db.execute("UPDATE transactions SET status='Pending',breakdown_json=? WHERE id=?",(json.dumps(items),row["transaction_id"]))
    if row["status"] == "failed":
        ledger.post_journal(db,reference=f"beneficiary_retry:transfer:{cur.lastrowid}",kind="beneficiary_retry",user_id=user_id,transaction_id=row["transaction_id"],
            description="Recommit salary balance for beneficiary payout retry",created_at=ts,
            postings=[ledger.Posting(ledger.salary_account(user_id),"debit",row["amount_kobo"]),ledger.Posting(ledger.clearing_account(user_id),"credit",row["amount_kobo"])],
            metadata={"previous_transfer_id":transfer_id})
    return cur.lastrowid


def handle_event(db: sqlite3.Connection, event: str, data: dict) -> dict:
    """Apply a signed Paystack transfer webhook using the provider reference as the key."""
    reference = str(data.get("reference") or "")
    if not reference:
        return {"ignored": True}
    row = db.execute("SELECT * FROM transfers WHERE idempotency_key=? AND provider='paystack'", (reference,)).fetchone()
    if not row:
        return {"ignored": True}
    mapping = {"transfer.success": "success", "transfer.failed": "failed", "transfer.reversed": "reversed"}
    outcome = mapping.get(event)
    if not outcome:
        return {"ignored": True}
    state = _settle(db, row, outcome, reason=str(data.get("reason") or data.get("message") or ""),
                    code=str(data.get("transfer_code") or "") or None)
    return {"updated": True, "transfer_id": row["id"], "status": state}
