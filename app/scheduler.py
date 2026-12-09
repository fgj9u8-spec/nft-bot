"""Цикл проверки источников.

* ошибка источника НЕ порождает событий и не стирает накопленные данные;
* «не обнаружено» ставится только после ПОЛНОГО успешного сканирования всех коллекций категории;
* первое сканирование коллекции — базовая загрузка: данные сохраняются, но без лавины уведомлений;
* за один цикл отправляется ограниченное число сообщений, остальное видно в интерфейсе.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from .analysis import anomalies as an
from .analysis.market import estimate_for, group_key
from .analysis.signals import classify, dedup_key
from .filters import passes
from .models import Anomaly, Category, Event, Listing, Signal, SignalLevel
from .notify import format_anomaly, format_signal
from .sources.base import NotSupported, Source, SourceAuthError, SourceError
from .storage import Storage

log = logging.getLogger("nft_bot.scheduler")
Send = Callable[[str], Awaitable[None]]
MAX_NOTIFY_PER_SCAN = 15


def level_enabled(storage: Storage, level: SignalLevel) -> bool:
    default = "0" if level == SignalLevel.NORMAL else "1"
    return storage.get_setting(f"level.{level.value}", default) == "1"


def category_enabled(storage: Storage, category: Category) -> bool:
    return storage.get_setting(f"notify.{category.value}", "1") == "1"


class Notifier:
    """Применяет настройки уведомлений, фильтры, защиту от повторов и лимит на цикл."""

    def __init__(self, storage: Storage, send: Send, bypass_filters: bool, limit: int = MAX_NOTIFY_PER_SCAN):
        self.storage, self.send, self.bypass, self.limit = storage, send, bypass_filters, limit
        self.sent = 0
        self.suppressed = 0
        self._filters = storage.list_filters()

    async def handle(self, sig: Signal, event: Event) -> None:
        l = sig.listing
        allowed = (level_enabled(self.storage, sig.level) and category_enabled(self.storage, l.category)
                   and (self.bypass or passes(l, self._filters)))
        notified = False
        if allowed:
            dk = dedup_key(sig, event)
            if not self.storage.was_sent(dk):
                if self.sent < self.limit:
                    await self.send(format_signal(sig))
                    self.storage.mark_sent(dk)
                    self.sent += 1
                    notified = True
                else:
                    self.suppressed += 1
        self.storage.log_signal(sig, notified)

    async def anomaly(self, a: Anomaly) -> None:
        if level_enabled(self.storage, SignalLevel.INTERESTING) and self.sent < self.limit:
            await self.send(format_anomaly(a))
            self.sent += 1

    async def finish(self) -> None:
        if self.suppressed:
            await self.send(f"…и ещё {self.suppressed} сигналов не показано, чтобы не засорять чат. "
                            "Смотри разделы «Важные» и «Интересные».")


async def _process(storage: Storage, events: list[Event], notifier: Notifier) -> int:
    combos = [attrs for _i, _c, attrs in storage.list_combos(Category.GIFT)]
    pools: dict[Category, list[Listing]] = {}
    seen_groups: set[str] = set()
    n = 0
    for ev in events:
        cat = ev.listing.category
        pool = pools.setdefault(cat, storage.active_listings(cat))
        n += 1
        for sig in classify(ev, pool, combos):
            await notifier.handle(sig, ev)
        gk = group_key(ev.listing)
        if gk and gk not in seen_groups:
            seen_groups.add(gk)
            est = estimate_for(ev.listing, pool)
            if est.count:
                storage.add_market_snapshot(gk, est.count, est.median, est.minimum, est.maximum, est.average)
    return n


async def scan_watches(storage: Storage, source: Source, send: Send, res: dict[str, int]) -> None:
    notifier = Notifier(storage, send, bypass_filters=True)  # наблюдаемые объекты — всегда интересны владельцу
    for _wid, category, key in storage.list_watches():
        if category not in source.categories:
            continue
        try:
            listing = await source.fetch_one(category, key)
        except SourceError as exc:
            storage.record_source_error(source.name, str(exc))
            res["errors"] += 1
            log.warning("источник %s: %s", source.name, exc)
            continue
        except Exception as exc:  # неожиданный сбой не должен ронять цикл
            storage.record_source_error(source.name, f"{type(exc).__name__}: {exc}")
            res["errors"] += 1
            log.exception("источник %s упал", source.name)
            continue
        storage.record_source_success(source.name)
        res["checked"] += 1
        if listing is not None:
            res["events"] += await _process(storage, storage.upsert_listing(listing), notifier)
    await notifier.finish()
    res["sent"] += notifier.sent


async def scan_mass(storage: Storage, source: Source, send: Send, res: dict[str, int]) -> None:
    try:
        results = await source.scan()
    except SourceAuthError as exc:
        storage.record_source_error(source.name, str(exc))
        res["errors"] += 1
        return
    except (SourceError, NotSupported) as exc:
        storage.record_source_error(source.name, str(exc))
        res["errors"] += 1
        return
    except Exception as exc:
        storage.record_source_error(source.name, f"{type(exc).__name__}: {exc}")
        res["errors"] += 1
        log.exception("источник %s упал", source.name)
        return
    notifier = Notifier(storage, send, bypass_filters=False)
    seen_by_cat: dict[Category, set[str]] = defaultdict(set)
    all_complete: dict[Category, bool] = defaultdict(lambda: True)
    for r in results:
        if r.error:
            storage.record_source_error(source.name, r.error)
            res["errors"] += 1
        else:
            storage.record_source_success(source.name)
        res["checked"] += len(r.listings)
        seen_by_cat[r.category].update(l.uid for l in r.listings)
        all_complete[r.category] = all_complete[r.category] and r.complete and not r.error
        baseline_key = f"baseline:{r.scope}"
        first = storage.get_meta(baseline_key) is None
        prev_count = storage.last_complete_scan_count(source.name, r.scope)
        events: list[Event] = []
        for l in r.listings:
            events.extend(storage.upsert_listing(l))
        if first and not r.error:
            storage.set_meta(baseline_key, datetime.now(timezone.utc).isoformat())
            log.info("%s: базовая загрузка, %d объявлений, без уведомлений", r.scope, len(r.listings))
        else:
            res["events"] += await _process(storage, events, notifier)
            for found in (an.count_change(prev_count, len(r.listings)) if r.complete else None,
                          an.synchronized_price_changes(events)):
                if found:
                    await notifier.anomaly(found)
        if not r.error:
            storage.log_scan(source.name, r.scope, len(r.listings), r.complete)
    for cat, seen in seen_by_cat.items():
        if all_complete[cat]:
            # только для категорий, у которых ВСЕ коллекции источника получены полностью
            gone = storage.mark_not_detected(source.name, cat, seen)
            if gone:
                await _process(storage, gone, notifier)
    await notifier.finish()
    res["sent"] += notifier.sent


async def scan_once(storage: Storage, sources: list[Source], send: Send) -> dict[str, int]:
    res = {"checked": 0, "events": 0, "sent": 0, "errors": 0}
    for source in sources:
        if source.capabilities.lookup_single:
            await scan_watches(storage, source, send, res)
        if source.capabilities.list_active:
            await scan_mass(storage, source, send, res)
    storage.set_meta("last_scan", datetime.now(timezone.utc).isoformat())
    return res


async def run_forever(storage: Storage, sources: list[Source], send: Send, interval: int,
                      stop: asyncio.Event | None = None) -> None:
    while stop is None or not stop.is_set():
        try:
            log.info("скан завершён: %s", await scan_once(storage, sources, send))
        except Exception:
            log.exception("ошибка цикла сканирования")
        try:
            if stop is None:
                await asyncio.sleep(interval)
            else:
                await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
