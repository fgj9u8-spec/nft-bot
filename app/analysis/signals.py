"""Классификация событий в сигналы трёх уровней с объяснением причин."""
from __future__ import annotations

from ..models import Category, Event, EventKind, Listing, Signal, SignalLevel
from .market import (
    DISCOUNT_THRESHOLD, MIN_RELIABLE, MarketEstimate, discount_vs_median, estimate_for, frequency,
)

INTERESTING_DISCOUNT = 0.15
SHARP_DROP = 0.20          # падение цены самого объявления за одно изменение
RARE_COMBO_SHARE = 0.05    # доля сочетания в выборке, ниже которой оно считается «редким в выборке»
MIN_COMBO_SAMPLE = 20


def _confidence(est: MarketEstimate) -> str:
    if est.reliable and est.count >= 2 * MIN_RELIABLE:
        return "высокая"
    return "средняя" if est.reliable else "низкая"


def dedup_key(sig: Signal, event: Event) -> str:
    """Повтор уведомления возможен только при реально изменившихся данных (цена/статус/вид сигнала)."""
    l = sig.listing
    return f"{l.uid}|{sig.level.value}|{sig.kind}|{l.status.value}|{l.price}"


def matches_combo(l: Listing, combo: dict[str, str]) -> bool:
    return bool(combo) and all(l.attributes.get(k, "").lower() == v.lower() for k, v in combo.items())


def classify(event: Event, pool: list[Listing], combos: list[dict[str, str]] | None = None) -> list[Signal]:
    l = event.listing
    signals: list[Signal] = []
    indicators: list[tuple[str, str]] = []  # (код, пояснение)

    est = estimate_for(l, pool)
    signals.append(Signal(
        level=SignalLevel.NORMAL, kind=event.kind.value, listing=l,
        reason=_normal_reason(event), data_used="снимок объявления",
        comparable_count=est.count, confidence="высокая",
    ))

    priced = event.kind in (EventKind.NEW_LISTING, EventKind.PRICE_CHANGED, EventKind.REAPPEARED)
    if priced and l.price is not None and est.median:
        d = discount_vs_median(l.price, est.median)
        if d >= DISCOUNT_THRESHOLD and est.reliable:
            signals.append(Signal(
                level=SignalLevel.IMPORTANT, kind="discount", listing=l,
                reason=f"Цена на {d:.0%} ниже медианы сопоставимых активных объявлений",
                data_used=f"цена {l.price} {l.currency}, медиана {est.median:g}, выборка {est.count}",
                comparable_count=est.count, confidence=_confidence(est),
                cannot_confirm="Не подтверждает ни спрос, ни возможность перепродажи.",
            ))
        elif d >= DISCOUNT_THRESHOLD:
            signals.append(Signal(
                level=SignalLevel.INTERESTING, kind="discount_preliminary", listing=l,
                reason=f"Предварительно: цена на {d:.0%} ниже медианы, но данных мало",
                data_used=f"выборка {est.count} из {MIN_RELIABLE} необходимых",
                comparable_count=est.count, confidence="низкая",
                cannot_confirm="Недостаточно данных для надёжной оценки.",
            ))
        elif d >= INTERESTING_DISCOUNT and est.reliable:
            indicators.append(("discount", f"цена на {d:.0%} ниже медианы"))
            signals.append(Signal(
                level=SignalLevel.INTERESTING, kind="discount_moderate", listing=l,
                reason=f"Цена заметно ниже медианы ({d:.0%})",
                data_used=f"медиана {est.median:g}, выборка {est.count}",
                comparable_count=est.count, confidence=_confidence(est),
            ))

    if event.kind == EventKind.PRICE_CHANGED and event.old_price and event.new_price is not None:
        drop = (event.old_price - event.new_price) / event.old_price
        if drop >= SHARP_DROP:
            indicators.append(("sharp_drop", f"цена упала на {drop:.0%}"))
            signals.append(Signal(
                level=SignalLevel.INTERESTING, kind="sharp_price_drop", listing=l,
                reason=f"Цена снижена на {drop:.0%}: {event.old_price:g} → {event.new_price:g} {l.currency}",
                data_used="история цены этого объявления",
                comparable_count=est.count, confidence="высокая",
            ))

    if l.category == Category.GIFT and event.kind in (EventKind.NEW_LISTING, EventKind.REAPPEARED):
        sample = [x for x in pool if x.attributes.get("collection") == l.attributes.get("collection")]
        freq = frequency(sample, ("model", "backdrop", "symbol"), l)
        if freq and freq.sample_size >= MIN_COMBO_SAMPLE and freq.share <= RARE_COMBO_SHARE:
            indicators.append(("rare_combo", "сочетание редко встречается в выборке"))
            signals.append(Signal(
                level=SignalLevel.INTERESTING, kind="rare_combo_in_sample", listing=l,
                reason=f"Model + Backdrop + Symbol: {freq.occurrences} из {freq.sample_size} в выборке",
                data_used="частота полного сочетания характеристик",
                comparable_count=freq.sample_size, confidence="низкая", cannot_confirm=freq.caveat,
            ))

    # Сочетания, которые владелец сам отметил как интересные: показываем независимо от цены.
    if l.category == Category.GIFT and event.kind in (EventKind.NEW_LISTING, EventKind.REAPPEARED):
        for combo in combos or []:
            if matches_combo(l, combo):
                label = " + ".join(f"{k}={v}" for k, v in sorted(combo.items()))
                signals.append(Signal(
                    level=SignalLevel.INTERESTING, kind="highlighted_combo", listing=l,
                    reason=f"Совпало с отмеченным вами сочетанием: {label}",
                    data_used="характеристики объявления", comparable_count=est.count, confidence="высокая",
                    cannot_confirm="Привлекательность сочетания субъективна: это не оценка стоимости и не спрос.",
                ))
                break

    if len(indicators) >= 2 and not any(s.level == SignalLevel.IMPORTANT for s in signals):
        signals.append(Signal(
            level=SignalLevel.IMPORTANT, kind="multiple_indicators", listing=l,
            reason="Несколько независимых признаков: " + "; ".join(t for _, t in indicators),
            data_used=", ".join(code for code, _ in indicators),
            comparable_count=est.count, confidence="средняя",
            cannot_confirm="Совпадение признаков не подтверждает ценность объекта.",
        ))
    return signals


def _normal_reason(event: Event) -> str:
    return {
        EventKind.NEW_LISTING: "Появилось новое объявление",
        EventKind.PRICE_CHANGED: f"Цена изменена: {event.old_price} → {event.new_price}",
        EventKind.STATUS_CHANGED: f"Изменился статус: {event.detail}",
        EventKind.REAPPEARED: "Объект снова появился",
        EventKind.ATTRIBUTES_CHANGED: "Обновились характеристики",
    }[event.kind]
