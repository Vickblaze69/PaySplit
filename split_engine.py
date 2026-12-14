"""PaySplit split engine: a pure function from (salary, funds, rules) to a split plan.

It reads no clock, database or provider, so the same input always gives the same
plan. The rules it enforces come from the PRD:

- FR-14 / section 9.2: each rule has one destination; one rule per destination.
- FR-15: priority 1 (runs first) to 10 (runs last). Equal priorities run in the
  order the rules were created. A percentage is taken from the ORIGINAL
  confirmed salary, and that base never shrinks as earlier rules run.
- FR-19: each rule is checked against the funds left after earlier allocations.
  A rule is funded in full or skipped as "Skipped - Insufficient Funds" with its
  requested and available amounts; there is no partial payment. Later rules are
  still checked. Whatever is left stays in the salary account.
- Rounding: a percentage share rounds DOWN to the whole kobo, so the total
  allocated can never be more than the funds available.

Every amount is an int of kobo (100 kobo = N1). Percentages are basis points
(1% = 100 bps, 100% = 10,000 bps). Floats are rejected.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Literal

MIN_PRIORITY = 1
MAX_PRIORITY = 10
BPS_PER_WHOLE = 10_000

Method = Literal["fixed", "percentage"]
DestinationType = Literal["savings", "wallet", "destination", "beneficiary"]

SKIP_LABELS = {
    "insufficient_funds": "Skipped - Insufficient Funds",
    "zero_amount": "Skipped - Amount Rounds to Zero",
}


class SplitRuleError(ValueError):
    """A rule set the engine refuses to run. The message is safe to show a user."""


@dataclass(frozen=True)
class SplitRule:
    rule_id: str
    name: str
    destination_type: DestinationType
    destination_ref: str
    method: Method
    # Kobo for a fixed rule, basis points for a percentage rule.
    value: int
    priority: int
    # Breaks priority ties: the lower number was created first.
    created_order: int
    active: bool = True


@dataclass(frozen=True)
class Allocation:
    position: int
    rule_id: str
    name: str
    destination_type: str
    destination_ref: str
    method: str
    value: int
    priority: int
    requested_kobo: int
    available_kobo: int
    allocated_kobo: int
    outcome: Literal["allocated", "skipped"]
    skip_reason: str | None

    def as_dict(self) -> dict:
        return {
            "position": self.position,
            "rule_id": self.rule_id,
            "label": self.name,
            "kind": self.destination_type,
            "destination_ref": self.destination_ref,
            "method": self.method,
            "value": self.value,
            "priority": self.priority,
            "requested_kobo": self.requested_kobo,
            "available_kobo": self.available_kobo,
            "allocated_kobo": self.allocated_kobo,
            "outcome": self.outcome,
            "skip_reason": self.skip_reason,
            "skip_label": SKIP_LABELS.get(self.skip_reason or ""),
        }


@dataclass(frozen=True)
class SplitPlan:
    base_kobo: int
    available_kobo: int
    allocations: list[Allocation] = field(default_factory=list)
    total_allocated_kobo: int = 0
    remainder_kobo: int = 0

    @property
    def status(self) -> str:
        """Overall outcome for a run where every allocation settles at once (FR-19)."""
        done = sum(1 for a in self.allocations if a.outcome == "allocated")
        if done == 0:
            return "Failed"
        return "Successful" if done == len(self.allocations) else "Partially Completed"


def _require_int(value, what: str) -> int:
    # bool is an int subclass in Python; a float is never accepted as money.
    if isinstance(value, bool) or not isinstance(value, int):
        raise SplitRuleError(f"{what} must be a whole number, got {type(value).__name__}.")
    return value


def percent_of(amount_kobo: int, basis_points: int) -> int:
    """basis_points of amount_kobo, rounded DOWN to the whole kobo."""
    _require_int(amount_kobo, "Amount")
    _require_int(basis_points, "Percentage")
    if amount_kobo < 0 or basis_points < 0:
        raise SplitRuleError("Amounts and percentages cannot be negative.")
    return amount_kobo * basis_points // BPS_PER_WHOLE


def validate_rule(rule: SplitRule) -> None:
    if not rule.rule_id:
        raise SplitRuleError("A rule needs an id.")
    if not rule.destination_ref:
        raise SplitRuleError(f"Rule '{rule.name}' has no destination.")
    priority = _require_int(rule.priority, f"Priority for '{rule.name}'")
    if not MIN_PRIORITY <= priority <= MAX_PRIORITY:
        raise SplitRuleError(f"Priority for '{rule.name}' must be from 1 to 10.")
    value = _require_int(rule.value, f"Amount for '{rule.name}'")
    if rule.method == "fixed":
        if value <= 0:
            raise SplitRuleError(f"The fixed amount for '{rule.name}' must be more than N0.")
    elif rule.method == "percentage":
        if not 0 < value <= BPS_PER_WHOLE:
            raise SplitRuleError(f"The percentage for '{rule.name}' must be more than 0% and at most 100%.")
    else:
        raise SplitRuleError(f"Rule '{rule.name}' has an unknown allocation method.")


def assert_percentages_fit(rules: Iterable[SplitRule]) -> None:
    """Refuse a rule set whose active percentage rules add up to more than 100%.

    Such a set could never be fully funded. Fixed amounts are not judged here: the
    salary is unknown until it arrives, and the engine skips what does not fit.
    """
    total = sum(r.value for r in rules if r.active and r.method == "percentage")
    if total > BPS_PER_WHOLE:
        raise SplitRuleError(
            f"Your percentage rules add up to {total / 100:g}%, which is more than 100%."
        )


def order_rules(rules: Iterable[SplitRule]) -> list[SplitRule]:
    """Execution order: priority ascending, then creation order, then id (total and deterministic)."""
    return sorted(rules, key=lambda r: (r.priority, r.created_order, r.rule_id))


def plan_split(salary_kobo: int, rules: Iterable[SplitRule], available_kobo: int | None = None) -> SplitPlan:
    """Plan a split. Pure: no I/O, no clock, no mutation of its input.

    salary_kobo is the original confirmed salary (the base for every percentage).
    available_kobo is what is free to allocate now; it defaults to the salary.
    """
    _require_int(salary_kobo, "Salary")
    if salary_kobo <= 0:
        raise SplitRuleError("The salary amount must be more than N0.")
    available = salary_kobo if available_kobo is None else _require_int(available_kobo, "Available funds")
    if available < 0:
        raise SplitRuleError("Available funds cannot be negative.")

    active = [r for r in rules if r.active]
    seen_ids: set[str] = set()
    seen_destinations: set[tuple[str, str]] = set()
    for rule in active:
        validate_rule(rule)
        if rule.rule_id in seen_ids:
            raise SplitRuleError(f"Rule '{rule.name}' appears twice.")
        seen_ids.add(rule.rule_id)
        key = (rule.destination_type, rule.destination_ref)
        if key in seen_destinations:
            raise SplitRuleError(f"'{rule.name}' already has a rule. Each destination can have one rule.")
        seen_destinations.add(key)
    assert_percentages_fit(active)

    remaining = available
    allocations: list[Allocation] = []
    for position, rule in enumerate(order_rules(active), start=1):
        requested = rule.value if rule.method == "fixed" else percent_of(salary_kobo, rule.value)
        available_now = remaining
        if requested == 0:
            reason: str | None = "zero_amount"
        elif requested > available_now:
            reason = "insufficient_funds"
        else:
            reason = None
            remaining -= requested
        allocations.append(
            Allocation(
                position=position,
                rule_id=rule.rule_id,
                name=rule.name,
                destination_type=rule.destination_type,
                destination_ref=rule.destination_ref,
                method=rule.method,
                value=rule.value,
                priority=rule.priority,
                requested_kobo=requested,
                available_kobo=available_now,
                allocated_kobo=requested if reason is None else 0,
                outcome="allocated" if reason is None else "skipped",
                skip_reason=reason,
            )
        )

    total = sum(a.allocated_kobo for a in allocations)
    remainder = available - total
    # If this ever fails the engine is wrong: stop rather than move money.
    if remainder < 0 or remainder != remaining:
        raise AssertionError("Split engine invariant broken: allocations exceed available funds.")
    return SplitPlan(
        base_kobo=salary_kobo,
        available_kobo=available,
        allocations=allocations,
        total_allocated_kobo=total,
        remainder_kobo=remainder,
    )
