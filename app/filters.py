"""Фильтры наблюдения: условия внутри категории работают совместно (логическое И)."""
from __future__ import annotations

from .models import Category, Listing

ALLOWED_ATTRS = ("collection", "model", "backdrop", "symbol", "source", "price_type")


def _value(l: Listing, attr: str) -> str | None:
    if attr == "source":
        return l.source
    if attr == "price_type":
        return l.price_type.value
    return l.attributes.get(attr)


def passes(l: Listing, filters: list[tuple[Category, str, str]]) -> bool:
    conds = [(a, v) for c, a, v in filters if c == l.category]
    for attr, want in conds:
        got = _value(l, attr)
        if got is None or got.strip().lower() != want.strip().lower():
            return False
    return True
