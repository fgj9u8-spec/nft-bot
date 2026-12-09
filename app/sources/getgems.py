"""Getgems Public REST API (Read API) — официальный источник с документацией.

Что подтверждено документацией (github.com/getgems-io/nft-contracts/docs/read-api-en.md):
  * GET https://api.getgems.io/public-api/v1/nfts/on-sale/{collectionAddress}
  * заголовок Authorization: <API KEY> (ключ платный, выдаётся на getgems.io/public-api)
  * ответ {"success": true, "response": {"items": [...], "cursor": "..."}}
  * элемент: address, name, image, attributes[], sale{type, currency, minBid, lastBidAmount, ...}
  * лимит: 400 запросов / 5 минут с одного IP

Что НЕ подтверждено (помечено в коде):
  * имя параметра постраничной загрузки в запросе (используется «cursor» по имени поля ответа);
  * поле цены фиксированной продажи (используется «fullPrice» по OpenAPI-описанию из вторичных источников);
  * формат элементов attributes (разбираем защитно, нераспознанное игнорируем, ничего не выдумываем);
  * формат ссылки на страницу NFT.
Приватные GraphQL-эндпоинты сайта Getgems не используются.
"""
from __future__ import annotations

import re
from typing import Any

from ..config import CollectionSpec
from ..http import HttpError, JsonHttp
from ..models import Category, Listing, ListingStatus, PriceType
from .base import Capabilities, ScanResult, Source, SourceAuthError, SourceError

BASE = "https://api.getgems.io/public-api/v1/nfts/on-sale"
NANO = 1_000_000_000
CAT = {"gift": Category.GIFT, "username": Category.USERNAME, "number": Category.NUMBER}


def _nano(v: Any) -> float | None:
    try:
        return int(v) / NANO
    except (TypeError, ValueError):
        return None


def parse_sale(sale: dict[str, Any]) -> tuple[float | None, PriceType, str]:
    """Возвращает (цена, тип цены, валюта). Неизвестный формат -> цена None, а не выдуманное значение."""
    currency = str(sale.get("currency") or "")
    if str(sale.get("type", "")).lower() == "auction":
        price = _nano(sale.get("lastBidAmount")) or _nano(sale.get("minBid"))
        return price, PriceType.AUCTION, currency
    for field_name in ("fullPrice", "price"):  # fullPrice — не подтверждено нашей проверкой
        if sale.get(field_name) is not None:
            return _nano(sale[field_name]), PriceType.FIXED, currency
    return None, PriceType.UNKNOWN, currency


def parse_attributes(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, list):
        return out
    for a in raw:
        if not isinstance(a, dict):
            continue
        name = a.get("trait_type") or a.get("traitType") or a.get("name") or a.get("key")
        value = a.get("value")
        if name is None or value is None or isinstance(value, (dict, list)):
            continue
        out[re.sub(r"\s+", "_", str(name).strip().lower())] = str(value).strip()
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def parse_item(item: dict[str, Any], spec: CollectionSpec) -> Listing | None:
    address = item.get("address")
    sale = item.get("sale")
    if not address or not isinstance(sale, dict):
        return None  # без адреса или без продажи это не объявление
    category = CAT[spec.category]
    name = str(item.get("name") or "")
    if category == Category.USERNAME:
        key = name.lstrip("@").strip().lower()
    elif category == Category.NUMBER:
        key = re.sub(r"\D", "", name)
    else:
        key = _slug(name)
    if not key:
        return None
    price, ptype, currency = parse_sale(sale)
    attrs = parse_attributes(item.get("attributes"))
    attrs.setdefault("collection", spec.label)
    return Listing(
        source="getgems", external_id=str(address), category=category, key=key, title=name or key,
        price=price, currency=currency, price_type=ptype, status=ListingStatus.ACTIVE,
        seller=item.get("actualOwnerAddress") or item.get("ownerAddress"),
        url=f"https://getgems.io/nft/{address}",  # формат ссылки — предположение
        image_url=str(item.get("image") or ""), attributes=attrs,
    )


class GetgemsSource(Source):
    name = "getgems"
    categories = (Category.GIFT, Category.USERNAME, Category.NUMBER)

    def __init__(self, api_key: str, collections: tuple[CollectionSpec, ...], http: JsonHttp,
                 max_pages: int = 5) -> None:
        self._key = api_key
        self.collections = collections
        self.http = http
        self.max_pages = max_pages
        enabled = bool(api_key and collections)
        self.capabilities = Capabilities(list_active=enabled)
        if not api_key:
            self.status_text = "не настроен: нужен GETGEMS_API_KEY (платный Read API)"
        elif not collections:
            self.status_text = "не настроены коллекции (GETGEMS_COLLECTIONS)"
        else:
            self.status_text = f"массовое сканирование, коллекций: {len(collections)}"

    async def _page(self, address: str, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        try:
            data = await self.http.get_json(
                f"{BASE}/{address}", headers={"Authorization": self._key},
                params={"cursor": cursor} if cursor else None)
        except HttpError as exc:
            if exc.status in (401, 403):
                raise SourceAuthError(f"Getgems: {exc}") from None
            raise SourceError(f"Getgems: {exc}") from None
        resp = data.get("response") if isinstance(data, dict) else None
        if not isinstance(data, dict) or data.get("success") is not True or not isinstance(resp, dict) \
                or not isinstance(resp.get("items"), list):
            raise SourceError("Getgems: неожиданный формат ответа")
        nxt = resp.get("cursor")
        return resp["items"], (str(nxt) if nxt else None)

    async def scan(self) -> list[ScanResult]:
        results: list[ScanResult] = []
        for spec in self.collections:
            res = ScanResult(category=CAT[spec.category], scope=f"getgems:{spec.label}")
            cursor: str | None = None
            for page_no in range(self.max_pages):
                try:
                    items, cursor = await self._page(spec.address, cursor)
                except SourceAuthError:
                    raise
                except SourceError as exc:
                    res.complete, res.error = False, str(exc)
                    break
                for it in items:
                    if isinstance(it, dict):
                        l = parse_item(it, spec)
                        if l:
                            res.listings.append(l)
                if not cursor:
                    break
            else:
                res.complete = False  # упёрлись в лимит страниц: список не полный
            results.append(res)
        return results
