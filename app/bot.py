"""Telegram-интерфейс (Bot API, long polling). Доступ только владельцу по Telegram ID."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Protocol

from .config import Settings
from .filters import ALLOWED_ATTRS
from .http import HttpError, JsonHttp
from .models import Category
from .sources.base import Source
from .storage import Storage
from .ui import Keyboard, Panels

log = logging.getLogger("nft_bot.bot")

HELP = (
    "Кнопки: /menu — главная панель.\n\n"
    "Команды:\n"
    "/status — состояние бота и источников\n"
    "/new, /important, /interesting — списки\n"
    "/item <№> — карточка, /history [№] — история\n"
    "/anomalies — наблюдаемые закономерности\n"
    "/watch gift|username|number <значение> — точечное наблюдение\n"
    "/watches, /unwatch <ID>\n"
    "/filter set gift model=Rose backdrop=Black | /filter show | /filter clear gift\n"
    "/combo add gift model=Rose backdrop=Black | /combo list | /combo del <ID>\n"
    "/settings — настройки уведомлений\n"
    "/help — эта справка"
)
START = ("Личный бот мониторинга Telegram Gifts, collectible usernames и numbers.\n"
         "Показывает наблюдаемые данные, не даёт торговых рекомендаций и ничего не покупает и не продаёт.\n\n"
         + HELP)
CATEGORY_ALIASES = {"gift": Category.GIFT, "username": Category.USERNAME, "number": Category.NUMBER}
COMBO_ATTRS = ("collection", "model", "backdrop", "symbol")
KV = re.compile(r"([A-Za-z_]+)=(.+?)(?=\s+[A-Za-z_]+=|$)")

Reply = tuple[str, Keyboard | None]


class Client(Protocol):
    async def send_message(self, chat_id: int, text: str, reply_markup: Keyboard | None = None) -> None: ...
    async def edit_message(self, chat_id: int, message_id: int, text: str,
                           reply_markup: Keyboard | None = None) -> None: ...
    async def answer_callback(self, callback_id: str, text: str = "") -> None: ...
    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]: ...


class TelegramClient:
    """Тонкий клиент Bot API. Токен есть только в URL и никогда не попадает в сообщения об ошибках."""

    def __init__(self, token: str, api_base: str = "https://api.telegram.org", http: JsonHttp | None = None):
        self._http = http or JsonHttp(timeout=45.0, retries=1)
        self._base = f"{api_base}/bot{token}"

    async def _call(self, method: str, payload: dict[str, Any], timeout: float | None = None) -> Any:
        try:
            data = await self._http.post_json(f"{self._base}/{method}", json_body=payload, timeout=timeout)
        except HttpError as exc:
            raise RuntimeError(f"Telegram {method}: {exc}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            desc = data.get("description", "ошибка") if isinstance(data, dict) else "неверный ответ"
            raise RuntimeError(f"Telegram {method}: {desc}")
        return data["result"]

    async def send_message(self, chat_id: int, text: str, reply_markup: Keyboard | None = None) -> None:
        chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
        for n, chunk in enumerate(chunks):
            payload: dict[str, Any] = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
            if reply_markup and n == len(chunks) - 1:
                payload["reply_markup"] = {"inline_keyboard": reply_markup}
            await self._call("sendMessage", payload)

    async def edit_message(self, chat_id: int, message_id: int, text: str,
                           reply_markup: Keyboard | None = None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text[:4000],
                                   "disable_web_page_preview": True}
        if reply_markup is not None:
            payload["reply_markup"] = {"inline_keyboard": reply_markup}
        await self._call("editMessageText", payload)

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})

    async def get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        return await self._call("getUpdates", payload, timeout=timeout + 15)


def parse_kv(text: str) -> dict[str, str]:
    return {m.group(1).lower(): m.group(2).strip() for m in KV.finditer(text)}


class Bot:
    def __init__(self, settings: Settings, storage: Storage, sources: list[Source], client: Client) -> None:
        self.settings, self.storage, self.sources, self.client = settings, storage, sources, client
        self.panels = Panels(settings, storage, sources)

    async def notify_owner(self, text: str) -> None:
        await self.client.send_message(self.settings.owner_id, text)

    # ---------- входящие обновления ----------
    async def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            await self._handle_callback(update["callback_query"])
            return
        msg = update.get("message")
        if not msg:
            return
        if (msg.get("from") or {}).get("id") != self.settings.owner_id:
            log.info("сообщение от постороннего ID проигнорировано")
            return  # посторонним не отвечаем
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        reply, kb = self.dispatch(text)
        if reply:
            await self.client.send_message(msg["chat"]["id"], reply, kb)

    async def _handle_callback(self, cb: dict[str, Any]) -> None:
        if (cb.get("from") or {}).get("id") != self.settings.owner_id:
            return  # даже не подтверждаем нажатие постороннему
        data = cb.get("data") or ""
        msg = cb.get("message") or {}
        kind, _, rest = data.partition(":")
        note = ""
        if kind == "set":
            note = "Переключено" if self.panels.toggle(rest) else "Неизвестная настройка"
            screen, arg = "settings", None
        elif kind in ("go", "item", "ana", "his"):
            screen, _, arg = (rest.partition(":") if kind == "go" else (kind, ":", rest))
            arg = arg or None
        else:
            screen, arg = "main", None
        text, kb = self.panels.render(screen, arg)
        try:
            if msg.get("message_id") and msg.get("chat"):
                await self.client.edit_message(msg["chat"]["id"], msg["message_id"], text, kb)
        except RuntimeError as exc:
            if "not modified" not in str(exc):
                log.warning("не удалось обновить сообщение: %s", exc)
        try:
            await self.client.answer_callback(cb.get("id", ""), note)
        except RuntimeError:
            pass

    # ---------- команды ----------
    def dispatch(self, text: str) -> Reply:
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        screens = {"/menu": "main", "/panel": "main", "/status": "status", "/stats": "status",
                   "/sources": "sources", "/new": "new", "/important": "important",
                   "/interesting": "interesting", "/events": "events", "/anomalies": "anomalies",
                   "/settings": "settings", "/analytics": "analytics"}
        if cmd == "/start":
            return START, self.panels.render("main")[1]
        if cmd == "/help":
            return HELP, None
        if cmd in screens:
            return self.panels.render(screens[cmd])
        if cmd == "/item":
            return self.panels.render("item", rest)
        if cmd == "/history":
            return self.panels.render("his", rest) if rest else self.panels.render("history")
        if cmd == "/watch":
            return self.cmd_watch(rest.split()), None
        if cmd == "/watches":
            return self.panels.render("watches")
        if cmd == "/unwatch":
            return self.cmd_unwatch(rest.split()), None
        if cmd == "/filter":
            return self.cmd_filter(rest), None
        if cmd == "/combo":
            return self.cmd_combo(rest), None
        return "Неизвестная команда. /help", None

    def _lookup_sources(self) -> list[Source]:
        return [s for s in self.sources if s.capabilities.lookup_single]

    def cmd_watch(self, args: list[str]) -> str:
        if len(args) != 2 or args[0].lower() not in CATEGORY_ALIASES:
            return "Формат: /watch gift <slug> | /watch username <name> | /watch number <номер>"
        category = CATEGORY_ALIASES[args[0].lower()]
        key = args[1].lstrip("@+").strip()
        if not key or len(key) > 64 or not all(c.isalnum() or c in "-_" for c in key):
            return "Некорректное значение: допустимы буквы, цифры, '-' и '_' (до 64 символов)."
        wid, created = self.storage.add_watch(category, key)
        out = (f"Добавлено: {category.value} {key.lower()} (ID {wid})" if created
               else f"Уже наблюдается: {category.value} {key.lower()} (ID {wid})")
        if not self._lookup_sources():
            out += ("\n⚠️ Ни один источник пока не умеет точечные запросы, поэтому это наблюдение само "
                    "не обновляется. Объекты из массового сканирования (Getgems) видны в разделах "
                    "«Подарки / Имена / Номера». Подробности: /sources")
        return out

    def cmd_unwatch(self, args: list[str]) -> str:
        if len(args) != 1 or not args[0].isdigit():
            return "Формат: /unwatch <ID> (ID из /watches)"
        return "Удалено." if self.storage.remove_watch(int(args[0])) else "Наблюдение с таким ID не найдено."

    def cmd_filter(self, rest: str) -> str:
        words = rest.split(maxsplit=2)
        sub = words[0].lower() if words else "show"
        if sub == "show":
            f = self.storage.list_filters()
            return "Фильтры:\n" + "\n".join(f"{c.value}: {a}={v}" for c, a, v in f) if f else "Фильтров нет."
        if sub == "clear" and len(words) >= 2 and words[1].lower() in CATEGORY_ALIASES:
            n = self.storage.clear_filters(CATEGORY_ALIASES[words[1].lower()])
            return f"Фильтры очищены ({n})."
        if sub == "set" and len(words) == 3 and words[1].lower() in CATEGORY_ALIASES:
            kv = parse_kv(words[2])
            bad = [k for k in kv if k not in ALLOWED_ATTRS]
            if not kv or bad:
                return f"Допустимые поля: {', '.join(ALLOWED_ATTRS)}" + (f". Неизвестно: {', '.join(bad)}" if bad else "")
            for k, v in kv.items():
                self.storage.set_filter(CATEGORY_ALIASES[words[1].lower()], k, v)
            return "Фильтр сохранён: все условия категории работают вместе (И)."
        return "Формат: /filter set gift model=Rose backdrop=Black | /filter show | /filter clear gift"

    def cmd_combo(self, rest: str) -> str:
        words = rest.split(maxsplit=2)
        sub = words[0].lower() if words else "list"
        if sub == "list":
            c = self.storage.list_combos()
            return "Отмеченные сочетания:\n" + "\n".join(
                f"{i}: {cat.value} " + ", ".join(f"{k}={v}" for k, v in a.items()) for i, cat, a in c) if c \
                else "Отмеченных сочетаний нет."
        if sub == "del" and len(words) >= 2 and words[1].isdigit():
            return "Удалено." if self.storage.remove_combo(int(words[1])) else "Сочетание не найдено."
        if sub == "add" and len(words) == 3 and words[1].lower() == "gift":
            kv = parse_kv(words[2])
            bad = [k for k in kv if k not in COMBO_ATTRS]
            if len(kv) < 2 or bad:
                return f"Нужно минимум 2 поля из: {', '.join(COMBO_ATTRS)}"
            cid, new = self.storage.add_combo(Category.GIFT, kv)
            return (f"Сочетание добавлено (ID {cid}). Это ваша субъективная отметка: "
                    "бот сообщит о таких подарках независимо от цены." if new else f"Уже есть (ID {cid}).")
        return "Формат: /combo add gift model=Rose backdrop=Black | /combo list | /combo del <ID>"

    # ---------- опрос ----------
    async def poll_forever(self, stop: asyncio.Event | None = None) -> None:
        offset: int | None = None
        backoff = 1.0
        while stop is None or not stop.is_set():
            try:
                updates = await self.client.get_updates(offset, timeout=30)
                backoff = 1.0
                for u in updates:
                    offset = u["update_id"] + 1
                    try:
                        await self.handle_update(u)
                    except Exception:
                        log.exception("ошибка обработки сообщения")
            except Exception as exc:
                log.warning("опрос Telegram не удался: %s", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
