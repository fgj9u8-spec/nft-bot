"""Поиск наблюдаемых закономерностей. Выводы описывают ДАННЫЕ, а не людей или намерения:
система не утверждает, что разные аккаунты связаны, и не называет что-либо мошенничеством."""
from __future__ import annotations

from collections import Counter, defaultdict

from ..models import Anomaly, Category, Event, EventKind, Listing
from .market import GIFT_COMPARABLE_ATTRS

NOTE_ACCOUNTS = "Не доказывает связь между аккаунтами и не показывает намерений."


def _sig(l: Listing) -> tuple:
    if l.category == Category.GIFT:
        return (l.source, l.category.value, l.currency, *(l.attributes.get(a) for a in GIFT_COMPARABLE_ATTRS))
    return (l.source, l.category.value, l.currency, len(l.key))


def price_clusters(listings: list[Listing], min_size: int = 5, min_share: float = 0.4) -> list[Anomaly]:
    groups: dict[tuple, list[Listing]] = defaultdict(list)
    for l in listings:
        if l.price is not None:
            groups[_sig(l)].append(l)
    out: list[Anomaly] = []
    for sig, items in groups.items():
        if len(items) < min_size:
            continue
        price, n = Counter(i.price for i in items).most_common(1)[0]
        if n >= min_size and n / len(items) >= min_share:
            out.append(Anomaly(
                "price_cluster",
                f"{n} из {len(items)} сопоставимых объявлений стоят одинаково: {price:g} {items[0].currency}",
                "Одинаковая цена у заметной доли сопоставимых объявлений",
                "низкая",
                "Возможно, это обычный нижний уровень цены (floor). " + NOTE_ACCOUNTS,
                [i.rid for i in items if i.price == price and i.rid is not None]))
    return out


def near_duplicates(listings: list[Listing], min_size: int = 3) -> list[Anomaly]:
    groups: dict[tuple, list[Listing]] = defaultdict(list)
    for l in listings:
        if l.price is not None and l.category == Category.GIFT:
            groups[(*_sig(l), l.price)].append(l)
    out: list[Anomaly] = []
    for key, items in groups.items():
        if len(items) >= min_size:
            out.append(Anomaly(
                "identical_listings",
                f"{len(items)} объявлений с совпадающими характеристиками и ценой {items[0].price:g} "
                f"{items[0].currency}",
                "Совпадают публичные характеристики и цена",
                "низкая", "Характеристики подарков могут повторяться естественно. " + NOTE_ACCOUNTS,
                [i.rid for i in items if i.rid is not None]))
    return out


def seller_concentration(listings: list[Listing], min_size: int = 5, min_share: float = 0.3) -> list[Anomaly]:
    by_cat: dict[tuple[str, str], list[Listing]] = defaultdict(list)
    for l in listings:
        by_cat[(l.source, l.category.value)].append(l)
    out: list[Anomaly] = []
    for (source, cat), items in by_cat.items():
        sellers = Counter(i.seller for i in items if i.seller)
        if not sellers:
            continue
        addr, n = sellers.most_common(1)[0]
        if n >= min_size and n / len(items) >= min_share:
            out.append(Anomaly(
                "seller_concentration",
                f"Публичный адрес …{addr[-6:]} выставил {n} из {len(items)} активных объявлений ({source}, {cat})",
                "Заметная доля объявлений приходится на один публичный адрес",
                "средняя", "Крупные продавцы встречаются на любом рынке. " + NOTE_ACCOUNTS,
                [i.rid for i in items if i.seller == addr and i.rid is not None]))
    return out


def count_change(previous: int | None, current: int, min_abs: int = 10, min_ratio: float = 0.3) -> Anomaly | None:
    if previous is None or previous <= 0:
        return None
    diff = current - previous
    if abs(diff) >= min_abs and abs(diff) / previous >= min_ratio:
        sign = "выросло" if diff > 0 else "сократилось"
        return Anomaly("count_change", f"Число активных объявлений {sign}: {previous} → {current}",
                       "Резкое изменение количества предложений между полными сканированиями", "средняя",
                       "Причина неизвестна: массовая публикация, снятие или сбой данных источника.")
    return None


def synchronized_price_changes(events: list[Event], min_count: int = 5, min_ratio: float = 0.8) -> Anomaly | None:
    ch = [e for e in events if e.kind == EventKind.PRICE_CHANGED and e.old_price and e.new_price is not None]
    if len(ch) < min_count:
        return None
    down = sum(1 for e in ch if e.new_price < e.old_price)
    up = len(ch) - down
    major = max(down, up)
    if major / len(ch) < min_ratio:
        return None
    word = "снижена" if down >= up else "повышена"
    return Anomaly("synchronized_price_changes",
                   f"За один цикл у {len(ch)} объявлений изменилась цена, у {major} из них она {word}",
                   "Синхронное изменение цен у многих объявлений", "средняя",
                   "Может быть реакцией на рынок или обновлением данных. " + NOTE_ACCOUNTS,
                   [e.listing.rid for e in ch if e.listing.rid is not None])


def detect_all(listings: list[Listing]) -> list[Anomaly]:
    return price_clusters(listings) + near_duplicates(listings) + seller_concentration(listings)
