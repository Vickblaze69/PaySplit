"""Exact money primitives for PaySplit's financial domain.

Amounts are represented as integer kobo internally and converted to JSON numbers only at the API boundary.
"""
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from typing import Any

CENT = Decimal("0.01")
HUNDRED = Decimal("100")


def to_cents(value: Any, field: str, *, allow_zero: bool = True) -> int:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field} must be a number")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a number")
    if not amount.is_finite():
        raise ValueError(f"{field} must be finite")
    amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    cents = int(amount * HUNDRED)
    if cents < 0 or (not allow_zero and cents == 0):
        raise ValueError(f"{field} must be greater than zero" if not allow_zero else f"{field} cannot be negative")
    return cents


def percentage_to_basis_points(value: Any, field: str = "Percentage") -> int:
    points = to_cents(value, field)
    if points > 10000:
        raise ValueError(f"{field} must be between 0 and 100")
    return points


def percentage_amount_cents(amount_cents: int, basis_points: int) -> int:
    return int((Decimal(amount_cents) * Decimal(basis_points) / Decimal(10000)).quantize(Decimal("1"), rounding=ROUND_DOWN))


def from_cents(cents: int) -> float:
    return float((Decimal(cents) / HUNDRED).quantize(CENT))
