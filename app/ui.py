"""Экраны Telegram-интерфейса: чистые функции «хранилище -> (текст, клавиатура)».

Компактно для телефона: в карточках главное, подробная аналитика открывается отдельной кнопкой.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .analysis import anomalies as an
from .analysis.market import (
    GIFT_COMPARABLE_ATTRS, discount_vs_median, distribution, estimate_for, frequency, group_key, spread,
)
from .config import Settings
from .models import Category, Listing, SignalLevel
from .sources.base import Source
from .sources.registry import PLANNED
from .storage import Storage

Keyboard = list[list[dict[str, str]]]
MAX_TEXT = 3900
CAT_TITLE = {Category.GIFT: "Подарки", Category.USERNAME: "Имена", Category.NUMBER: "Номера"}
SCREEN_CAT = {"gifts": Category.GIFT, "usernames": Category.USERNAME, "numbers": Category.NUMBER}
TOGGLES = {
    "notify.gift": "Подарки", "notify.username": "Имена", "notify.number": "Номера",
    "level.normal": "Обычные события", "level.interesting": "Интересные сигналы",
    "level.important": "Важные сигналы",
}
TOGGLE_DEFAULT = {"level.normal": "0"}


def btn(text: str, data: str) -> dict[str, str]:
    return {"text": text, "callback_data": data}


def _ago(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        mins = int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() // 60)
    except ValueError:
        return "—"
    return "только что" if mins < 1 else f"{mins} мин назад" if mins < 120 else f"{mins // 60} ч назад"


def price_str(l: Listing) -> str:
    return f"{l.price:g} {l.currency}".strip() if l.price is not None else "цена не указана"


def line(l: Listing) -> str:
    kind = {"auction": " (аукцион)", "fixed": "", "offer": " (оффер)"}.get(l.price_type.value, "")
    return f"#{l.rid} {l.title or l.key} — {price_str(l)}{kind}"


def _num_buttons(ids: list[int], prefix: str = "item") -> Keyboard:
    rows: Keyboard = []
    for i in range(0, len(ids), 5):
        rows.append([btn(f"#{x}", f"{prefix}:{x}") for x in ids[i:i + 5]])
    return rows


class Panels:
    def __init__(self, settings: Settings, storage: Storage, sources: list[Source]) -> None:
        self.settings, self.storage, self.sources = settings, storage, sources

    # ---------- маршрутизация ----------
    def render(self, screen: str, arg: str | None = None) -> tuple[str, Keyboard]:
        fn = getattr(self, f"s_{screen}", None)
        text, kb = fn(arg) if fn else ("Раздел не найден.", [])
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT - 1] + "…"
        return text, kb

    def toggle(self, key: str) -> bool:
        if key not in TOGGLES:
            return False
        cur = self.storage.get_setting(key, TOGGLE_DEFAULT.get(key, "1"))
        self.storage.set_setting(key, "0" if cur == "1" else "1")
        return True

    @staticmethod
    def _nav(refresh: str | None = None) -> list[dict[str, str]]:
        row = [btn("⬅ Главная", "go:main")]
        if refresh:
            row.insert(0, btn("🔄 Обновить", refresh))
        return row

    # ---------- экраны ----------
    def s_main(self, _a: str | None = None) -> tuple[str, Keyboard]:
        st = self.storage.stats()
        text = (f"NFT Bot — главная панель\nНаблюдений: {st['watches']} | активных объявлений: "
                f"{st['listings_active']}\nПоследнее сканирование: {_ago(self.storage.get_meta('last_scan'))}")
        kb = [
            [btn("📟 Статус", "go:status"), btn("🌐 Источники", "go:sources")],
            [btn("🆕 Новые", "go:new"), btn("🚨 Важные", "go:important")],
            [btn("🔎 Интересные", "go:interesting"), btn("• События", "go:events")],
            [btn("🎁 Подарки", "go:gifts"), btn("@ Имена", "go:usernames")],
            [btn("📞 Номера", "go:numbers"), btn("👁 Мои наблюдения", "go:watches")],
            [btn("📊 Аналитика", "go:analytics"), btn("🕘 История", "go:history")],
            [btn("⚙ Настройки", "go:settings")],
        ]
        return text, kb

    def s_status(self, _a: str | None = None) -> tuple[str, Keyboard]:
        st = self.storage.stats()
        sg = self.storage.signal_counts()
        sc = self.storage.scan_totals()
        lines = [
            "Состояние: бот запущен",
            f"Интервал сканирования: {self.settings.scan_interval} с",
            f"Последний цикл: {_ago(self.storage.get_meta('last_scan'))}",
            f"Сканирований: {sc['scans']} (полных: {sc['complete_scans']})",
            f"Объявлений в базе: {st['listings_total']} (активных {st['listings_active']})",
            f"Записей истории: {st['history_records']} | наблюдений: {st['watches']}",
            f"Сигналов: важных {sg['important']}, интересных {sg['interesting']}, обычных {sg['normal']}",
            f"Отправлено уведомлений: {st['notifications_sent']}",
            "",
            "Источники (см. также «Источники»):",
        ]
        for s in self.sources:
            lines.append(f"• {s.name}: {s.status_text}")
        lines.append("Массовое сканирование работает только у источников с пометкой «массовое сканирование».")
        return "\n".join(lines), [self._nav("go:status")]

    def s_sources(self, _a: str | None = None) -> tuple[str, Keyboard]:
        lines = ["Источники данных (реальное состояние):"]
        for s in self.sources:
            ss = self.storage.source_status(s.name)
            caps = [n for n, on in (("точечные запросы", s.capabilities.lookup_single),
                                    ("массовое сканирование", s.capabilities.list_active),
                                    ("поток новых", s.capabilities.stream_new)) if on]
            lines.append(f"\n• {s.name}: {s.status_text}")
            lines.append(f"  возможности: {', '.join(caps) or 'нет'}")
            if ss:
                lines.append(f"  успехов {ss.get('success_count', 0)}, ошибок {ss.get('error_count', 0)}; "
                             f"последний успех: {_ago(ss.get('last_success'))}")
                if ss.get("last_error"):
                    lines.append(f"  последняя ошибка ({_ago(ss.get('last_error_at'))}): {ss['last_error']}")
        for p in PLANNED:
            lines.append(f"\n• {p.name}: {p.status}")
        return "\n".join(lines), [self._nav("go:sources")]

    def _listing_screen(self, title: str, listings: list[Listing], refresh: str) -> tuple[str, Keyboard]:
        if not listings:
            return f"{title}\nПока пусто.", [self._nav(refresh)]
        text = title + "\n" + "\n".join(line(l) for l in listings)
        ids = [l.rid for l in listings if l.rid is not None]
        return text, _num_buttons(ids) + [self._nav(refresh)]

    def s_new(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._listing_screen("Новые объявления (последние 10):",
                                    self.storage.recent_listings(10), "go:new")

    def _signals_screen(self, level: SignalLevel, title: str) -> tuple[str, Keyboard]:
        rows = self.storage.recent_signals(level, 8)
        if not rows:
            return f"{title}\nПока нет.", [self._nav(f"go:{self._screen_of(level)}")]
        out, ids = [title], []
        for r in rows:
            out.append(f"\n#{r['rid'] or '?'} {r['title']}\n{r['reason']} | выборка {r['comparable_count']}, "
                       f"уверенность: {r['confidence']}")
            if r["rid"]:
                ids.append(r["rid"])
        return "\n".join(out), _num_buttons(ids) + [self._nav(f"go:{self._screen_of(level)}")]

    @staticmethod
    def _screen_of(level: SignalLevel) -> str:
        return {SignalLevel.IMPORTANT: "important", SignalLevel.INTERESTING: "interesting",
                SignalLevel.NORMAL: "events"}[level]

    def s_important(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._signals_screen(SignalLevel.IMPORTANT, "Важные сигналы:")

    def s_interesting(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._signals_screen(SignalLevel.INTERESTING, "Интересные сигналы:")

    def s_events(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._signals_screen(SignalLevel.NORMAL, "Обычные события:")

    def _category(self, cat: Category, refresh: str) -> tuple[str, Keyboard]:
        n = self.storage.count_active(cat)
        flt = ", ".join(f"{a}={v}" for c, a, v in self.storage.list_filters(cat)) or "нет"
        head = f"{CAT_TITLE[cat]}: активных {n}. Фильтры: {flt}\nСамые дешёвые:"
        return self._listing_screen(head, self.storage.cheapest_active(cat, 10), refresh)

    def s_gifts(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._category(Category.GIFT, "go:gifts")

    def s_usernames(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._category(Category.USERNAME, "go:usernames")

    def s_numbers(self, _a: str | None = None) -> tuple[str, Keyboard]:
        return self._category(Category.NUMBER, "go:numbers")

    def s_watches(self, _a: str | None = None) -> tuple[str, Keyboard]:
        ws = self.storage.list_watches()
        body = "\n".join(f"{i}. {c.value} {k}" for i, c, k in ws) or "Список пуст."
        hint = "\n\nДобавить: /watch gift|username|number <значение>\nУдалить: /unwatch <ID>"
        return "Мои наблюдения:\n" + body + hint, [self._nav("go:watches")]

    def s_item(self, arg: str | None) -> tuple[str, Keyboard]:
        l = self.storage.get_listing_by_rid(int(arg)) if arg and arg.isdigit() else None
        if not l:
            return "Объявление не найдено.", [self._nav()]
        lines = [line(l), f"Категория: {l.category.value} | Площадка: {l.source} | Статус: {l.status.value}"]
        lines += [f"{k}: {v}" for k, v in sorted(l.attributes.items())]
        lines.append(f"Первое обнаружение: {_ago(self.storage.first_seen(l.uid))}; "
                     f"появлялось раз: {self.storage.times_appeared(l.uid)}")
        if l.status.value == "not_detected":
            lines.append("Объявление больше не обнаружено (это не подтверждённая продажа).")
        if l.url:
            lines.append(l.url)
        return "\n".join(lines), [[btn("📊 Аналитика", f"ana:{l.rid}"), btn("🕘 История", f"his:{l.rid}")],
                                  self._nav()]

    def s_ana(self, arg: str | None) -> tuple[str, Keyboard]:
        l = self.storage.get_listing_by_rid(int(arg)) if arg and arg.isdigit() else None
        if not l:
            return "Объявление не найдено.", [self._nav()]
        pool = self.storage.active_listings(l.category)
        est = estimate_for(l, pool)
        out = [f"Аналитика: {line(l)}", est.note]
        if est.count:
            out.append(f"Медиана {est.median:g} | мин {est.minimum:g} | макс {est.maximum:g} | "
                       f"среднее {est.average:g} {l.currency}")
            sp = spread([x.price for x in pool if x.price is not None])
            if sp:
                out.append(f"Межквартильный диапазон по категории: {sp[0]:g}–{sp[1]:g}")
            if l.price is not None and est.median:
                d = discount_vs_median(l.price, est.median)
                tag = "" if est.reliable else " (предварительно: данных мало)"
                out.append(f"Цена {'ниже' if d >= 0 else 'выше'} медианы на {abs(d):.0%}{tag}")
        if l.category == Category.GIFT:
            sample = [x for x in pool if x.attributes.get("collection") == l.attributes.get("collection")]
            for label, attrs in (("Model", ("model",)), ("Backdrop", ("backdrop",)), ("Symbol", ("symbol",)),
                                 ("Model+Backdrop", ("model", "backdrop")),
                                 ("Model+Backdrop+Symbol", ("model", "backdrop", "symbol"))):
                f = frequency(sample, attrs, l)
                if f:
                    out.append(f"{label}: {f.occurrences} из {f.sample_size} ({f.share:.0%})")
            out.append("Частоты — по доступной выборке; это не подтверждённая редкость и не спрос.")
        gk = group_key(l)
        trend = self.storage.market_trend(gk, 5) if gk else []
        if trend:
            out.append("Медиана во времени (старые → новые): " +
                       " → ".join(f"{r['median']:g}" for r in reversed(trend) if r["median"] is not None))
        out.append("Это ориентир, а не точная рыночная стоимость.")
        return "\n".join(out), [[btn("🕘 История", f"his:{l.rid}"), btn("⬅ К объявлению", f"item:{l.rid}")]]

    def s_his(self, arg: str | None) -> tuple[str, Keyboard]:
        l = self.storage.get_listing_by_rid(int(arg)) if arg and arg.isdigit() else None
        if not l:
            return "Объявление не найдено.", [self._nav()]
        rows = self.storage.history_for(l.uid, 15)
        out = [f"История: {line(l)}"] + [
            f"{r['at'][:16].replace('T', ' ')} | {r['kind']} | "
            f"{(str(r['price']) + ' ' + (r['currency'] or '')) if r['price'] is not None else '—'}"
            f"{' | ' + r['detail'] if r['detail'] else ''}" for r in rows] if rows else ["История пуста."]
        return "\n".join(out), [[btn("⬅ К объявлению", f"item:{l.rid}")]]

    def s_history(self, _a: str | None = None) -> tuple[str, Keyboard]:
        rows = self.storage.history_recent(15)
        if not rows:
            return "История изменений пока пуста.", [self._nav("go:history")]
        out = ["Последние изменения:"] + [
            f"{r['at'][5:16].replace('T', ' ')} #{r['rid'] or '?'} {r['title'] or ''} — {r['kind']}"
            f"{' ' + r['detail'] if r['detail'] else ''}" for r in rows]
        ids = [r["rid"] for r in rows if r["rid"]]
        return "\n".join(out), _num_buttons(list(dict.fromkeys(ids))[:10], "his") + [self._nav("go:history")]

    def s_analytics(self, _a: str | None = None) -> tuple[str, Keyboard]:
        out = ["Аналитика рынка (по активным объявлениям):"]
        for cat in Category:
            out.append(f"• {CAT_TITLE[cat]}: активных {self.storage.count_active(cat)}")
        found = len(an.detect_all([l for c in Category for l in self.storage.active_listings(c)]))
        out.append(f"Закономерностей найдено: {found}")
        out.append("Цены сравниваются только среди сопоставимых активных объявлений; "
                   f"надёжная медиана — от 20 объявлений.")
        return "\n".join(out), [[btn("🧩 Закономерности", "go:anomalies")], self._nav("go:analytics")]

    def s_anomalies(self, _a: str | None = None) -> tuple[str, Keyboard]:
        items: list[Listing] = []
        for c in Category:
            items += self.storage.active_listings(c)
        found = an.detect_all(items)
        if not found:
            return "Закономерностей не обнаружено (или данных пока мало).", [self._nav("go:anomalies")]
        out = ["Наблюдаемые закономерности:"]
        for a in found[:6]:
            out.append(f"\n• {a.found}\n  Почему: {a.why}. Уверенность: {a.confidence}\n"
                       f"  Не подтверждено: {a.cannot_confirm}")
        ids = list(dict.fromkeys(i for a in found[:6] for i in a.listing_ids))[:10]
        return "\n".join(out), _num_buttons(ids) + [self._nav("go:anomalies")]

    def s_settings(self, _a: str | None = None) -> tuple[str, Keyboard]:
        kb: Keyboard = []
        row: list[dict[str, str]] = []
        for key, label in TOGGLES.items():
            on = self.storage.get_setting(key, TOGGLE_DEFAULT.get(key, "1")) == "1"
            row.append(btn(f"{'✅' if on else '⛔'} {label}", f"set:{key}"))
            if len(row) == 2:
                kb.append(row)
                row = []
        if row:
            kb.append(row)
        kb.append(self._nav())
        flt = "\n".join(f"{c.value}: {a}={v}" for c, a, v in self.storage.list_filters()) or "нет"
        cmb = "\n".join(f"{i}: " + ", ".join(f"{k}={v}" for k, v in a.items())
                        for i, _c, a in self.storage.list_combos()) or "нет"
        text = ("Настройки уведомлений (нажми, чтобы включить/выключить).\n"
                f"\nФильтры:\n{flt}\n\nОтмеченные сочетания:\n{cmb}\n\n"
                "Команды:\n/filter set gift model=Rose backdrop=Black\n/filter clear gift\n"
                "/combo add gift model=Rose backdrop=Black\n/combo del <ID>")
        return text, kb
