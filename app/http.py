"""Минимальный JSON-HTTP клиент на стандартной библиотеке (без внешних зависимостей).

* таймауты, ограниченные повторы с экспоненциальной паузой, соблюдение Retry-After;
* ограничение частоты запросов (min_interval);
* только HTTPS (http разрешён лишь для localhost — для тестов);
* URL и заголовки НИКОГДА не попадают в тексты ошибок (в URL Bot API лежит токен).
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from collections.abc import Awaitable, Callable

LOCAL_HOSTS = {"127.0.0.1", "localhost"}


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class JsonHttp:
    def __init__(self, min_interval: float = 0.0, timeout: float = 20.0, retries: int = 3,
                 backoff: float = 1.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.min_interval = min_interval
        self.timeout = timeout
        self.retries = max(1, retries)
        self.backoff = backoff
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last = 0.0

    @staticmethod
    def _check_url(url: str) -> None:
        p = urllib.parse.urlparse(url)
        if p.scheme != "https" and not (p.scheme == "http" and p.hostname in LOCAL_HOSTS):
            raise HttpError("разрешён только HTTPS")

    @staticmethod
    def _do(method: str, url: str, headers: dict[str, str], body: bytes | None,
            timeout: float) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (схема проверена)
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers or {}), exc.read() or b""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise HttpError(f"сетевая ошибка: {type(exc).__name__}") from None

    async def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        async with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            self._last = time.monotonic()

    async def request_json(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                           params: dict[str, str] | None = None, json_body: Any = None,
                           timeout: float | None = None) -> Any:
        self._check_url(url)
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        hdrs = {"Accept": "application/json", "User-Agent": "nft-bot/0.2", **(headers or {})}
        body = None
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        last_err = "неизвестная ошибка"
        for attempt in range(self.retries):
            await self._throttle()
            try:
                status, rh, raw = await asyncio.to_thread(self._do, method, url, hdrs, body,
                                                          timeout or self.timeout)
            except HttpError as exc:
                last_err = str(exc)
                status = None
            else:
                if status in (401, 403):
                    raise HttpError("доступ запрещён (проверь ключ/права)", status)
                if status == 429 or status >= 500:
                    last_err = f"HTTP {status}"
                    try:
                        delay = float(rh.get("Retry-After", ""))
                    except ValueError:
                        delay = self.backoff * (2 ** attempt)
                    if attempt + 1 < self.retries:
                        await self._sleep(min(delay, 60.0))
                    continue
                if status >= 400:
                    raise HttpError(f"HTTP {status}", status)
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    raise HttpError("ответ не JSON (возможно, превышен лимит запросов)", status) from None
            if attempt + 1 < self.retries:
                await self._sleep(min(self.backoff * (2 ** attempt), 60.0))
        raise HttpError(f"исчерпаны попытки: {last_err}")

    async def get_json(self, url: str, **kw: Any) -> Any:
        return await self.request_json("GET", url, **kw)

    async def post_json(self, url: str, **kw: Any) -> Any:
        return await self.request_json("POST", url, **kw)
