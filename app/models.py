"""Общие модели данных. Исходные характеристики источника не теряются: см. Listing.attributes и raw."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Category(str, Enum):
    GIFT = "gift"
    USERNAME = "username"
    NUMBER = "number"


class ListingStatus(str, Enum):
    ACTIVE = "active"
    # Объявление не обнаружено при последней проверке. Это НЕ подтверждённая продажа.
    NOT_DETECTED = "not_detected"
    SOLD = "sold"  # только при явном подтверждении источником


class PriceType(str, Enum):
    FIXED = "fixed"
    AUCTION = "auction"
    OFFER = "offer"
    UNKNOWN = "unknown"


class EventKind(str, Enum):
    NEW_LISTING = "new_listing"
    PRICE_CHANGED = "price_changed"
    STATUS_CHANGED = "status_changed"
    REAPPEARED = "reappeared"
    ATTRIBUTES_CHANGED = "attributes_changed"


class SignalLevel(str, Enum):
    NORMAL = "normal"
    INTERESTING = "interesting"
    IMPORTANT = "important"


@dataclass
class Listing:
    source: str
    external_id: str
    category: Category
    key: str  # ключ объекта: slug подарка, username или номер
    title: str = ""
    price: float | None = None
    currency: str = ""
    price_type: PriceType = PriceType.UNKNOWN
    status: ListingStatus = ListingStatus.ACTIVE
    seller: str | None = None  # только если публично доступен
    url: str = ""
    image_url: str = ""
    attributes: dict[str, str] = field(default_factory=dict)  # model, backdrop, symbol, collection...
    published_at: datetime | None = None
    seen_at: datetime = field(default_factory=utcnow)
    rid: int | None = None  # короткий номер в базе (для интерфейса), не часть данных источника

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.external_id}"


@dataclass
class Event:
    kind: EventKind
    listing: Listing
    old_price: float | None = None
    new_price: float | None = None
    detail: str = ""


@dataclass
class Signal:
    level: SignalLevel
    kind: str
    listing: Listing
    reason: str
    data_used: str
    comparable_count: int
    confidence: str  # "низкая" | "средняя" | "высокая"
    detected_at: datetime = field(default_factory=utcnow)
    cannot_confirm: str = ""


@dataclass
class Anomaly:
    """Наблюдаемая закономерность. Не доказательство связи аккаунтов или намерений."""
    kind: str
    found: str          # какие данные обнаружены
    why: str            # почему система обратила внимание
    confidence: str     # низкая | средняя | высокая
    cannot_confirm: str  # чего система не может подтвердить
    listing_ids: list[int] = field(default_factory=list)
