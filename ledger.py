"""Double-entry ledger for PaySplit (PRD FR-27, FR-28).

Rules:
- A journal is one money movement. It has a unique reference and at least two
  postings, and its debits equal its credits. A replayed event reuses the same
  reference, so it collides instead of posting twice.
- Every posting is a positive whole number of kobo.
- Journals and postings are append-only. Database triggers (see storage.py)
  refuse UPDATE and DELETE; a failed or reversed movement gets a NEW journal.
- Balances are never stored. They are the sum of an account's postings:
  an asset is debits minus credits; a liability is credits minus debits.

Accounts (all NGN):
  system:paystack:settlement  asset      Cash held at the payment provider.
  user:<id>:salary            liability  What PaySplit owes the user in the salary account.
  user:<id>:savings           liability  The user's savings pot.
  user:<id>:pot:<name>        liability  A named internal destination (the plan's % pot).
  user:<id>:transfer_clearing liability  Money committed to beneficiary payouts that
                                         have not been confirmed by the provider yet.

Movements:
  salary_received     Dr settlement        Cr user salary
  split_allocation    Dr user salary       Cr savings / pot / transfer_clearing
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

SETTLEMENT = "system:paystack:settlement"

_REFERENCE = re.compile(r"^[a-z_]+:[A-Za-z0-9:_.-]{1,180}$")


class LedgerError(ValueError):
    pass


def salary_account(user_id: int) -> str:
    return f"user:{user_id}:salary"


def savings_account(user_id: int) -> str:
    return f"user:{user_id}:savings"


def pot_account(user_id: int, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "pot"
    return f"user:{user_id}:pot:{slug}"


def clearing_account(user_id: int) -> str:
    return f"user:{user_id}:transfer_clearing"


def account_type(code: str) -> str:
    return "asset" if code.startswith("system:") else "liability"


@dataclass(frozen=True)
class Posting:
    account: str
    direction: str  # "debit" | "credit"
    amount_kobo: int


def check_journal(reference: str, postings: list[Posting]) -> None:
    if not _REFERENCE.match(reference):
        raise LedgerError(f"Invalid journal reference {reference!r}.")
    if len(postings) < 2:
        raise LedgerError(f"Journal {reference} needs at least two postings.")
    for p in postings:
        if p.direction not in ("debit", "credit"):
            raise LedgerError(f"Journal {reference}: unknown direction {p.direction!r}.")
        if isinstance(p.amount_kobo, bool) or not isinstance(p.amount_kobo, int) or p.amount_kobo <= 0:
            raise LedgerError(f"Journal {reference}: every posting must be a positive whole number of kobo.")
    debits = sum(p.amount_kobo for p in postings if p.direction == "debit")
    credits = sum(p.amount_kobo for p in postings if p.direction == "credit")
    if debits != credits:
        raise LedgerError(f"Journal {reference} does not balance: debits {debits}, credits {credits}.")


def post_journal(
    db: sqlite3.Connection,
    *,
    reference: str,
    kind: str,
    user_id: int,
    description: str,
    postings: list[Posting],
    created_at: str,
    transaction_id: int | None = None,
    payin_id: int | None = None,
    metadata: dict | None = None,
) -> int:
    """Write one balanced journal. Raises sqlite3.IntegrityError if the reference was already used."""
    check_journal(reference, postings)
    jid = db.execute(
        "INSERT INTO ledger_journals(reference,kind,user_id,transaction_id,payin_id,description,metadata_json,created_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (reference, kind, user_id, transaction_id, payin_id, description, json.dumps(metadata or {}, sort_keys=True), created_at),
    ).lastrowid
    for p in postings:
        db.execute(
            "INSERT INTO ledger_postings(journal_id,account_code,account_type,direction,amount_kobo,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (jid, p.account, account_type(p.account), p.direction, p.amount_kobo, created_at),
        )
    return jid


def transfer(debit: str, credit: str, amount_kobo: int) -> list[Posting]:
    return [Posting(debit, "debit", amount_kobo), Posting(credit, "credit", amount_kobo)]


def balance(db: sqlite3.Connection, account: str) -> int:
    """Balance in kobo, derived from postings only."""
    row = db.execute(
        "SELECT COALESCE(SUM(CASE direction WHEN 'debit' THEN amount_kobo ELSE 0 END),0) d,"
        " COALESCE(SUM(CASE direction WHEN 'credit' THEN amount_kobo ELSE 0 END),0) c"
        " FROM ledger_postings WHERE account_code=?",
        (account,),
    ).fetchone()
    d, c = int(row[0]), int(row[1])
    return d - c if account_type(account) == "asset" else c - d


def user_balances(db: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """Every ledger account belonging to the user, with its derived balance in kobo."""
    prefix = f"user:{user_id}:"
    rows = db.execute(
        "SELECT account_code,"
        " SUM(CASE direction WHEN 'credit' THEN amount_kobo ELSE -amount_kobo END) bal"
        " FROM ledger_postings WHERE account_code LIKE ? GROUP BY account_code ORDER BY account_code",
        (prefix + "%",),
    ).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def trial_balance(db: sqlite3.Connection) -> int:
    """Debits minus credits across the whole ledger. Always 0 if every journal balanced."""
    row = db.execute(
        "SELECT COALESCE(SUM(CASE direction WHEN 'debit' THEN amount_kobo ELSE -amount_kobo END),0) FROM ledger_postings"
    ).fetchone()
    return int(row[0])
