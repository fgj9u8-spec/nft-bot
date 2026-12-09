"""Рыночная аналитика по АКТИВНЫМ объявлениям.

Важно:
* медиана считается надёжной только при >= MIN_RELIABLE сопоставимых активных объявлениях;
* частота признака считается по доступной выборке и не доказывает редкость в коллекции или спрос;
* оценка — ориентир, а не точная рыночная стоимость.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from statistics import mean, median, quantiles

from ..models import Category, Listing, ListingStatus

MIN_RELIABLE = 20
DISCOUNT_THRESHOLD = 0.30  # цена на 30% и более ниже медианы

# Атрибуты, по которым подарки считаются сопоставимыми. ПРЕДПОЛОЖЕНИЕ первой версии:
# для имён и номеров сопоставимость определяется только длиной ключа.
GIFT_COMPARABLE_ATTRS = ("collection", "model", "backdrop", "symbol")


@dataclass(frozen=True)
class MarketEstimate:
    count: int
    median: float | None
    minimum: float | None
    maximum: float | None
    average: float | None
    reliable: bool

    @property
    def note(self) -> str:
        if self.count == 0:
            return "Нет сопоставимых объявлений"
        if not self.reliable:
            return f"Недостаточно данных для надёжной оценки ({self.count} из {MIN_RELIABLE})"
        return f"Оценка по {self.count} сопоставимым активным объявлениям"


def estimate(prices: list[float]) -> MarketEstimate:
    if not prices:
        return MarketEstimate(0, None, None, None, None, False)
    return MarketEstimate(
        count=len(prices), median=float(median(prices)), minimum=min(prices), maximum=max(prices),
        average=float(mean(prices)), reliable=len(prices) >= MIN_RELIABLE,
    )


def discount_vs_median(price: float, med: float) -> float:
    """Положительное значение — цена ниже медианы (0.3 = на 30% ниже)."""
    if med <= 0:
        return 0.0
    return (med - price) / med


def is_comparable(target: Listing, other: Listing) -> bool:
    if other.uid == target.uid or other.status != ListingStatus.ACTIVE:
        return False
    if other.category != target.category or other.source != target.source:
        return False
    if other.currency != target.currency or other.price_type != target.price_type:
        return False
    if other.price is None:
        return False
    if target.category == Category.GIFT:
        for attr in GIFT_COMPARABLE_ATTRS:
            t = target.attributes.get(attr)
            if t is None:  # нет данных у целевого объекта — корректно сравнивать нельзя
                return False
            if other.attributes.get(attr) != t:
                return False
        return True
    return len(other.key) == len(target.key)


def comparables(target: Listing, pool: list[Listing]) -> list[Listing]:
    return [o for o in pool if is_comparable(target, o)]


def estimate_for(target: Listing, pool: list[Listing]) -> MarketEstimate:
    return estimate([o.price for o in comparables(target, pool) if o.price is not None])


@dataclass(frozen=True)
class Frequency:
    value: tuple[str, ...]
    occurrences: int
    sample_size: int

    @property
    def share(self) -> float:
        return self.occurrences / self.sample_size if self.sample_size else 0.0

    @property
    def caveat(self) -> str:
        return (f"По доступной выборке из {self.sample_size} объявлений. "
                "Это не подтверждённая редкость во всей коллекции и не показатель спроса.")


def frequency(listings: list[Listing], attrs: tuple[str, ...], target: Listing) -> Frequency | None:
    """Частота сочетания attrs у target среди listings (выборка включает target, если он в ней есть)."""
    try:
        value = tuple(target.attributes[a] for a in attrs)
    except KeyError:
        return None
    counter: Counter[tuple[str, ...]] = Counter()
    total = 0
    for l in listings:
        if all(a in l.attributes for a in attrs):
            counter[tuple(l.attributes[a] for a in attrs)] += 1
            total += 1
    return Frequency(value, counter[value], total)


def group_key(l: Listing) -> str | None:
    """Ключ группы сопоставимости (согласован с is_comparable). None — группу определить нельзя."""
    base = f"{l.source}|{l.category.value}|{l.currency}|{l.price_type.value}"
    if l.category == Category.GIFT:
        vals = [l.attributes.get(a) for a in GIFT_COMPARABLE_ATTRS]
        if any(v is None for v in vals):
            return None
        return base + "|" + "|".join(vals)  # type: ignore[arg-type]
    return f"{base}|len={len(l.key)}"


def spread(prices: list[float]) -> tuple[float, float] | None:
    """Межквартильный диапазон (Q1, Q3); нужно минимум 4 значения."""
    if len(prices) < 4:
        return None
    q = quantiles(prices, n=4)
    return q[0], q[2]


def distribution(prices: list[float], bins: int = 5) -> list[tuple[float, float, int]]:
    if not prices:
        return []
    lo, hi = min(prices), max(prices)
    if lo == hi:
        return [(lo, hi, len(prices))]
    step = (hi - lo) / bins
    counts = [0] * bins
    for p in prices:
        counts[min(int((p - lo) / step), bins - 1)] += 1
    return [(lo + i * step, lo + (i + 1) * step, c) for i, c in enumerate(counts)]
