"""Форматирование уведомлений (обычный текст, без Markdown, чтобы не ломаться на спецсимволах)."""
from __future__ import annotations

from .models import Anomaly, Listing, Signal, SignalLevel

ICON = {SignalLevel.NORMAL: "•", SignalLevel.INTERESTING: "🔎", SignalLevel.IMPORTANT: "🚨"}
LABEL = {SignalLevel.NORMAL: "Событие", SignalLevel.INTERESTING: "Интересный сигнал",
         SignalLevel.IMPORTANT: "Важный сигнал"}


def format_attrs(l: Listing) -> str:
    if not l.attributes:
        return ""
    return "\n".join(f"{k}: {v}" for k, v in sorted(l.attributes.items()))


def format_signal(sig: Signal) -> str:
    l = sig.listing
    price = f"{l.price:g} {l.currency}".strip() if l.price is not None else "цена не указана"
    lines = [
        f"{ICON[sig.level]} {LABEL[sig.level]}: {l.title or l.key}",
        f"Категория: {l.category.value} | Площадка: {l.source}",
        f"Цена: {price}",
    ]
    attrs = format_attrs(l)
    if attrs:
        lines.append(attrs)
    lines.append(f"Причина: {sig.reason}")
    if sig.level != SignalLevel.NORMAL:
        lines.append(f"Данные: {sig.data_used}")
        lines.append(f"Сопоставимых объявлений: {sig.comparable_count} | Уверенность: {sig.confidence}")
        if sig.cannot_confirm:
            lines.append(f"Не подтверждено: {sig.cannot_confirm}")
    if l.url:
        lines.append(l.url)
    lines.append(f"Обнаружено: {sig.detected_at:%Y-%m-%d %H:%M} UTC")
    return "\n".join(lines)


def format_anomaly(a: Anomaly) -> str:
    return (f"🧩 Закономерность: {a.kind}\nНайдено: {a.found}\nПочему важно: {a.why}\n"
            f"Уверенность: {a.confidence}\nНе подтверждено: {a.cannot_confirm}")
