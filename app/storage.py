"""SQLite-хранилище: наблюдения, текущее состояние объявлений, история, события, статус источников."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .models import (
    Category, Event, EventKind, Listing, ListingStatus, PriceType, Signal, SignalLevel, utcnow,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(category, key)
);
CREATE TABLE IF NOT EXISTS listings (
    uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    title TEXT, price REAL, currency TEXT, price_type TEXT, status TEXT,
    seller TEXT, url TEXT, image_url TEXT, attributes TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    times_appeared INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_listings_cmp ON listings(category, status);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    price REAL, currency TEXT, status TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_uid ON history(uid, at);
CREATE TABLE IF NOT EXISTS sent_events (
    dedup_key TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_status (
    source TEXT PRIMARY KEY,
    last_success TEXT, last_error TEXT, last_error_at TEXT,
    error_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS filters (
    category TEXT NOT NULL, attr TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY(category, attr)
);
CREATE TABLE IF NOT EXISTS combos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, attrs TEXT NOT NULL,
    UNIQUE(category, attrs)
);
CREATE TABLE IF NOT EXISTS signals_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, level TEXT NOT NULL, kind TEXT NOT NULL,
    uid TEXT, title TEXT, reason TEXT, confidence TEXT, comparable_count INTEGER, notified INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signals_level ON signals_log(level, id);
CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT, group_key TEXT NOT NULL, at TEXT NOT NULL,
    count INTEGER, median REAL, minimum REAL, maximum REAL, average REAL
);
CREATE INDEX IF NOT EXISTS idx_market_group ON market_snapshots(group_key, id);
CREATE TABLE IF NOT EXISTS scan_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, scope TEXT NOT NULL,
    at TEXT NOT NULL, seen INTEGER NOT NULL, complete INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_scope ON scan_log(source, scope, id);
"""


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


class Storage:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------- наблюдения ----------
    def add_watch(self, category: Category, key: str) -> tuple[int, bool]:
        """Возвращает (id, создано_ли_новое)."""
        key = key.strip().lower()
        row = self.conn.execute(
            "SELECT id FROM watches WHERE category=? AND key=?", (category.value, key)
        ).fetchone()
        if row:
            return row["id"], False
        cur = self.conn.execute(
            "INSERT INTO watches(category, key, created_at) VALUES(?,?,?)",
            (category.value, key, utcnow().isoformat()),
        )
        self.conn.commit()
        return int(cur.lastrowid), True

    def list_watches(self) -> list[tuple[int, Category, str]]:
        rows = self.conn.execute("SELECT id, category, key FROM watches ORDER BY id").fetchall()
        return [(r["id"], Category(r["category"]), r["key"]) for r in rows]

    def remove_watch(self, watch_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM watches WHERE id=?", (watch_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # ---------- объявления ----------
    def _row_to_listing(self, r: sqlite3.Row) -> Listing:
        return Listing(
            source=r["source"], external_id=r["uid"].split(":", 1)[1],
            category=Category(r["category"]), key=r["key"], title=r["title"] or "",
            price=r["price"], currency=r["currency"] or "",
            price_type=PriceType(r["price_type"] or "unknown"),
            status=ListingStatus(r["status"]), seller=r["seller"], url=r["url"] or "",
            image_url=r["image_url"] or "", attributes=json.loads(r["attributes"] or "{}"),
            seen_at=datetime.fromisoformat(r["last_seen"]),
            rid=r["rid"] if "rid" in r.keys() else None,
        )

    def get_listing(self, uid: str) -> Listing | None:
        r = self.conn.execute("SELECT rowid AS rid, * FROM listings WHERE uid=?", (uid,)).fetchone()
        return self._row_to_listing(r) if r else None

    def _log(self, uid: str, kind: str, l: Listing, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO history(uid, at, kind, price, currency, status, detail) VALUES(?,?,?,?,?,?,?)",
            (uid, utcnow().isoformat(), kind, l.price, l.currency, l.status.value, detail),
        )

    def upsert_listing(self, l: Listing) -> list[Event]:
        """Сохраняет снимок, пишет историю и возвращает обнаруженные изменения."""
        events: list[Event] = []
        now = utcnow().isoformat()
        old = self.conn.execute("SELECT rowid AS rid, * FROM listings WHERE uid=?", (l.uid,)).fetchone()
        attrs = json.dumps(l.attributes, ensure_ascii=False, sort_keys=True)
        if old is None:
            self.conn.execute(
                """INSERT INTO listings(uid, source, category, key, title, price, currency, price_type,
                   status, seller, url, image_url, attributes, first_seen, last_seen)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (l.uid, l.source, l.category.value, l.key, l.title, l.price, l.currency,
                 l.price_type.value, l.status.value, l.seller, l.url, l.image_url, attrs, now, now),
            )
            self._log(l.uid, EventKind.NEW_LISTING.value, l)
            events.append(Event(EventKind.NEW_LISTING, l, new_price=l.price))
        else:
            prev_status = ListingStatus(old["status"])
            if prev_status != ListingStatus.ACTIVE and l.status == ListingStatus.ACTIVE:
                events.append(Event(EventKind.REAPPEARED, l, old_price=old["price"], new_price=l.price,
                                    detail=f"ранее статус: {prev_status.value}"))
                self._log(l.uid, EventKind.REAPPEARED.value, l)
                self.conn.execute(
                    "UPDATE listings SET times_appeared = times_appeared + 1 WHERE uid=?", (l.uid,))
            elif prev_status != l.status:
                events.append(Event(EventKind.STATUS_CHANGED, l,
                                    detail=f"{prev_status.value} → {l.status.value}"))
                self._log(l.uid, EventKind.STATUS_CHANGED.value, l,
                          f"{prev_status.value} → {l.status.value}")
            if old["price"] != l.price and l.price is not None and old["price"] is not None \
                    and old["currency"] == l.currency:
                events.append(Event(EventKind.PRICE_CHANGED, l, old_price=old["price"], new_price=l.price))
                self._log(l.uid, EventKind.PRICE_CHANGED.value, l, f"{old['price']} → {l.price}")
            if (old["attributes"] or "{}") != attrs:
                events.append(Event(EventKind.ATTRIBUTES_CHANGED, l, detail="характеристики обновлены"))
                self._log(l.uid, EventKind.ATTRIBUTES_CHANGED.value, l)
            self.conn.execute(
                """UPDATE listings SET title=?, price=?, currency=?, price_type=?, status=?, seller=?,
                   url=?, image_url=?, attributes=?, last_seen=? WHERE uid=?""",
                (l.title, l.price, l.currency, l.price_type.value, l.status.value, l.seller,
                 l.url, l.image_url, attrs, now, l.uid),
            )
        self.conn.commit()
        return events

    def mark_not_detected(self, source: str, category: Category, seen_uids: set[str]) -> list[Event]:
        """Только для источников, которые отдают ПОЛНЫЙ список активных. Это не подтверждённая продажа."""
        events: list[Event] = []
        rows = self.conn.execute(
            "SELECT uid FROM listings WHERE source=? AND category=? AND status=?",
            (source, category.value, ListingStatus.ACTIVE.value),
        ).fetchall()
        for r in rows:
            if r["uid"] in seen_uids:
                continue
            l = self.get_listing(r["uid"])
            assert l is not None
            l.status = ListingStatus.NOT_DETECTED
            self.conn.execute("UPDATE listings SET status=? WHERE uid=?", (l.status.value, l.uid))
            self._log(l.uid, EventKind.STATUS_CHANGED.value, l, "объявление больше не обнаружено")
            events.append(Event(EventKind.STATUS_CHANGED, l, detail="объявление больше не обнаружено"))
        self.conn.commit()
        return events

    def active_listings(self, category: Category) -> list[Listing]:
        rows = self.conn.execute(
            "SELECT rowid AS rid, * FROM listings WHERE category=? AND status=?",
            (category.value, ListingStatus.ACTIVE.value),
        ).fetchall()
        return [self._row_to_listing(r) for r in rows]

    def history_for(self, uid: str, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM history WHERE uid=? ORDER BY id DESC LIMIT ?", (uid, limit)
        ).fetchall()

    # ---------- защита от повторных уведомлений ----------
    def was_sent(self, dedup_key: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sent_events WHERE dedup_key=?", (dedup_key,)).fetchone() is not None

    def mark_sent(self, dedup_key: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO sent_events(dedup_key, sent_at) VALUES(?,?)",
            (dedup_key, utcnow().isoformat()))
        self.conn.commit()

    # ---------- состояние источников ----------
    def record_source_success(self, source: str) -> None:
        self.conn.execute(
            """INSERT INTO source_status(source, last_success, success_count) VALUES(?,?,1)
               ON CONFLICT(source) DO UPDATE SET last_success=excluded.last_success,
               success_count=success_count+1""",
            (source, utcnow().isoformat()))
        self.conn.commit()

    def record_source_error(self, source: str, error: str) -> None:
        self.conn.execute(
            """INSERT INTO source_status(source, last_error, last_error_at, error_count) VALUES(?,?,?,1)
               ON CONFLICT(source) DO UPDATE SET last_error=excluded.last_error,
               last_error_at=excluded.last_error_at, error_count=error_count+1""",
            (source, error[:300], utcnow().isoformat()))
        self.conn.commit()

    def source_status(self, source: str) -> dict:
        r = self.conn.execute("SELECT * FROM source_status WHERE source=?", (source,)).fetchone()
        return dict(r) if r else {}

    # ---------- общая статистика (только реальные счётчики) ----------
    def stats(self) -> dict[str, int]:
        c = self.conn
        one = lambda q: c.execute(q).fetchone()[0]  # noqa: E731
        return {
            "watches": one("SELECT COUNT(*) FROM watches"),
            "listings_total": one("SELECT COUNT(*) FROM listings"),
            "listings_active": one(
                f"SELECT COUNT(*) FROM listings WHERE status='{ListingStatus.ACTIVE.value}'"),
            "history_records": one("SELECT COUNT(*) FROM history"),
            "notifications_sent": one("SELECT COUNT(*) FROM sent_events"),
        }

    # ---------- служебное ----------
    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        self.conn.commit()

    def get_meta(self, key: str) -> str | None:
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None


    # ---------- идентификаторы и выборки для интерфейса ----------
    def get_listing_by_rid(self, rid: int) -> Listing | None:
        r = self.conn.execute("SELECT rowid AS rid, * FROM listings WHERE rowid=?", (rid,)).fetchone()
        return self._row_to_listing(r) if r else None

    def recent_listings(self, limit: int = 10, category: Category | None = None) -> list[Listing]:
        q, args = "SELECT rowid AS rid, * FROM listings", []
        if category:
            q += " WHERE category=?"
            args.append(category.value)
        rows = self.conn.execute(q + " ORDER BY first_seen DESC, rowid DESC LIMIT ?", (*args, limit)).fetchall()
        return [self._row_to_listing(r) for r in rows]

    def cheapest_active(self, category: Category, limit: int = 10) -> list[Listing]:
        rows = self.conn.execute(
            "SELECT rowid AS rid, * FROM listings WHERE category=? AND status=? AND price IS NOT NULL "
            "ORDER BY price ASC LIMIT ?", (category.value, ListingStatus.ACTIVE.value, limit)).fetchall()
        return [self._row_to_listing(r) for r in rows]

    def count_active(self, category: Category) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM listings WHERE category=? AND status=?",
                                 (category.value, ListingStatus.ACTIVE.value)).fetchone()[0]

    def history_recent(self, limit: int = 15) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT h.*, l.rowid AS rid, l.title AS title FROM history h LEFT JOIN listings l ON l.uid=h.uid "
            "ORDER BY h.id DESC LIMIT ?", (limit,)).fetchall()

    def times_appeared(self, uid: str) -> int:
        r = self.conn.execute("SELECT times_appeared FROM listings WHERE uid=?", (uid,)).fetchone()
        return r[0] if r else 0

    def first_seen(self, uid: str) -> str | None:
        r = self.conn.execute("SELECT first_seen FROM listings WHERE uid=?", (uid,)).fetchone()
        return r[0] if r else None

    # ---------- журнал сигналов ----------
    def log_signal(self, sig: Signal, notified: bool) -> None:
        self.conn.execute(
            "INSERT INTO signals_log(at, level, kind, uid, title, reason, confidence, comparable_count, notified) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (sig.detected_at.isoformat(), sig.level.value, sig.kind, sig.listing.uid,
             sig.listing.title or sig.listing.key, sig.reason, sig.confidence, sig.comparable_count,
             1 if notified else 0))
        self.conn.commit()

    def recent_signals(self, level: SignalLevel, limit: int = 10) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT s.*, l.rowid AS rid FROM signals_log s LEFT JOIN listings l ON l.uid=s.uid "
            "WHERE s.level=? ORDER BY s.id DESC LIMIT ?", (level.value, limit)).fetchall()

    def signal_counts(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT level, COUNT(*) AS n FROM signals_log GROUP BY level").fetchall()
        out = {lv.value: 0 for lv in SignalLevel}
        out.update({r["level"]: r["n"] for r in rows})
        return out

    # ---------- настройки уведомлений ----------
    def get_setting(self, key: str, default: str) -> str:
        r = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO settings(key, value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.conn.commit()

    # ---------- фильтры (работают совместно: все условия категории должны совпасть) ----------
    def set_filter(self, category: Category, attr: str, value: str) -> None:
        self.conn.execute("INSERT INTO filters(category, attr, value) VALUES(?,?,?) "
                          "ON CONFLICT(category, attr) DO UPDATE SET value=excluded.value",
                          (category.value, attr.lower(), value.strip()))
        self.conn.commit()

    def list_filters(self, category: Category | None = None) -> list[tuple[Category, str, str]]:
        q, args = "SELECT category, attr, value FROM filters", ()
        if category:
            q, args = q + " WHERE category=?", (category.value,)
        return [(Category(r["category"]), r["attr"], r["value"])
                for r in self.conn.execute(q + " ORDER BY category, attr", args).fetchall()]

    def clear_filters(self, category: Category) -> int:
        cur = self.conn.execute("DELETE FROM filters WHERE category=?", (category.value,))
        self.conn.commit()
        return cur.rowcount

    # ---------- избранные сочетания характеристик (субъективные, задаёт владелец) ----------
    def add_combo(self, category: Category, attrs: dict[str, str]) -> tuple[int, bool]:
        blob = json.dumps({k.lower(): v for k, v in attrs.items()}, ensure_ascii=False, sort_keys=True)
        r = self.conn.execute("SELECT id FROM combos WHERE category=? AND attrs=?",
                              (category.value, blob)).fetchone()
        if r:
            return r["id"], False
        cur = self.conn.execute("INSERT INTO combos(category, attrs) VALUES(?,?)", (category.value, blob))
        self.conn.commit()
        return int(cur.lastrowid), True

    def list_combos(self, category: Category | None = None) -> list[tuple[int, Category, dict[str, str]]]:
        q, args = "SELECT id, category, attrs FROM combos", ()
        if category:
            q, args = q + " WHERE category=?", (category.value,)
        return [(r["id"], Category(r["category"]), json.loads(r["attrs"]))
                for r in self.conn.execute(q + " ORDER BY id", args).fetchall()]

    def remove_combo(self, combo_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM combos WHERE id=?", (combo_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # ---------- динамика рынка ----------
    def add_market_snapshot(self, group_key: str, count: int, median: float | None, minimum: float | None,
                            maximum: float | None, average: float | None, min_gap_minutes: int = 60) -> bool:
        last = self.conn.execute("SELECT at FROM market_snapshots WHERE group_key=? ORDER BY id DESC LIMIT 1",
                                 (group_key,)).fetchone()
        if last and utcnow() - datetime.fromisoformat(last["at"]) < timedelta(minutes=min_gap_minutes):
            return False
        self.conn.execute(
            "INSERT INTO market_snapshots(group_key, at, count, median, minimum, maximum, average) "
            "VALUES(?,?,?,?,?,?,?)", (group_key, utcnow().isoformat(), count, median, minimum, maximum, average))
        self.conn.commit()
        return True

    def market_trend(self, group_key: str, limit: int = 6) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM market_snapshots WHERE group_key=? ORDER BY id DESC LIMIT ?",
                                 (group_key, limit)).fetchall()

    # ---------- журнал сканирований ----------
    def log_scan(self, source: str, scope: str, seen: int, complete: bool) -> None:
        self.conn.execute("INSERT INTO scan_log(source, scope, at, seen, complete) VALUES(?,?,?,?,?)",
                          (source, scope, utcnow().isoformat(), seen, 1 if complete else 0))
        self.conn.commit()

    def last_complete_scan_count(self, source: str, scope: str) -> int | None:
        r = self.conn.execute("SELECT seen FROM scan_log WHERE source=? AND scope=? AND complete=1 "
                              "ORDER BY id DESC LIMIT 1", (source, scope)).fetchone()
        return r["seen"] if r else None

    def scan_totals(self) -> dict[str, int]:
        r = self.conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(complete),0) AS c FROM scan_log").fetchone()
        return {"scans": r["n"], "complete_scans": r["c"]}
