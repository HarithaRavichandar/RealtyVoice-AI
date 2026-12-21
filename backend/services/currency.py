"""Centralized deterministic Indian Rupee (INR) formatting utilities."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

_CRORE = Decimal("10000000")
_LAKH = Decimal("100000")


def parse_inr_amount(value: Any) -> Optional[Decimal]:
    """Parse a positive rupee amount into Decimal, or return None if missing/invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not amount.is_finite() or amount <= 0:
        return None
    return amount


def _format_unit_number(amount: Decimal, unit: Decimal) -> str:
    scaled = (amount / unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = format(scaled, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_inr(value: Any, *, missing: str = "Price not stated") -> str:
    """Format an Indian rupee amount into readable ₹ lakh / crore display text."""
    amount = parse_inr_amount(value)
    if amount is None:
        return missing
    if amount >= _CRORE:
        return f"₹{_format_unit_number(amount, _CRORE)} crore"
    if amount >= _LAKH:
        return f"₹{_format_unit_number(amount, _LAKH)} lakh"
    return f"₹{int(amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP)):,}"


def format_inr_spoken(value: Any, *, missing: str = "price not stated") -> str:
    """Format an Indian rupee amount into speech-friendly words without currency symbols."""
    amount = parse_inr_amount(value)
    if amount is None:
        return missing
    if amount >= _CRORE:
        return f"{_format_unit_number(amount, _CRORE)} crore rupees"
    if amount >= _LAKH:
        return f"{_format_unit_number(amount, _LAKH)} lakh rupees"
    return f"{int(amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP)):,} rupees"


def format_budget_range(budget_min: Any, budget_max: Any) -> Optional[str]:
    """Format a min/max rupee budget into authoritative display text."""
    lo = parse_inr_amount(budget_min)
    hi = parse_inr_amount(budget_max)
    if lo is not None and hi is not None:
        lo_str = format_inr(lo)
        hi_str = format_inr(hi)
        return lo_str if lo == hi else f"{lo_str} to {hi_str}"
    if lo is not None:
        return f"above {format_inr(lo)}"
    if hi is not None:
        return f"up to {format_inr(hi)}"
    return None


def format_budget_range_spoken(budget_min: Any, budget_max: Any) -> Optional[str]:
    """Format a min/max rupee budget into speech-friendly words."""
    lo = parse_inr_amount(budget_min)
    hi = parse_inr_amount(budget_max)
    if lo is not None and hi is not None:
        lo_str = format_inr_spoken(lo)
        hi_str = format_inr_spoken(hi)
        return lo_str if lo == hi else f"{lo_str} to {hi_str}"
    if lo is not None:
        return f"above {format_inr_spoken(lo)}"
    if hi is not None:
        return f"up to {format_inr_spoken(hi)}"
    return None
