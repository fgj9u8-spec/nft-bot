"""Конфигурация из переменных окружения и локального .env."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MIN_SCAN_INTERVAL = 60


class ConfigError(ValueError):
    pass


def load_dotenv(path: str | Path = ".env") -> None:
    """Минимальный разбор .env без зависимостей. Уже заданные переменные не трогает."""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# Единственная коллекция, адрес которой приведён в официальной документации Getgems Read API
# (пример запроса для коллекции Telegram Usernames).
DEFAULT_GETGEMS_COLLECTIONS = "username:usernames=EQCA14o1-VWhS2efqoh_9M1b_A9DtKTuoqfmkn83AbJzwnPi"
_ADDR_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


@dataclass(frozen=True)
class CollectionSpec:
    category: str  # gift | username | number
    label: str
    address: str


@dataclass(frozen=True)
class Settings:
    bot_token: str
    owner_id: int
    db_path: str = "data/nft_bot.db"
    scan_interval: int = 300
    apiton_base_url: str = ""
    getgems_api_key: str = ""
    getgems_collections: tuple[CollectionSpec, ...] = ()
    request_min_interval: float = 1.0
    getgems_max_pages: int = 5
    telegram_api_base: str = "https://api.telegram.org"

    def __repr__(self) -> str:  # токены и ключи не должны попадать в логи
        return (
            f"Settings(owner_id={self.owner_id}, db_path={self.db_path!r}, "
            f"scan_interval={self.scan_interval}, apiton_base_url={self.apiton_base_url!r}, "
            f"getgems_key={'set' if self.getgems_api_key else 'unset'}, "
            f"collections={len(self.getgems_collections)})"
        )


def parse_collections(raw: str) -> tuple[CollectionSpec, ...]:
    """Формат: category:label=address, через запятую. Пример: gift:lootbag=EQ...,number:n888=EQ..."""
    out: list[CollectionSpec] = []
    for part in (x.strip() for x in raw.split(",")):
        if not part:
            continue
        try:
            head, address = part.split("=", 1)
            category, label = head.split(":", 1)
        except ValueError as exc:
            raise ConfigError(f"GETGEMS_COLLECTIONS: неверный элемент {part!r}") from exc
        category, label, address = category.strip().lower(), label.strip(), address.strip()
        if category not in ("gift", "username", "number"):
            raise ConfigError(f"GETGEMS_COLLECTIONS: неизвестная категория {category!r}")
        if not label or not all(c.isalnum() or c in "-_" for c in label):
            raise ConfigError(f"GETGEMS_COLLECTIONS: некорректная метка {label!r}")
        if len(address) != 48 or not set(address) <= _ADDR_OK:
            raise ConfigError(f"GETGEMS_COLLECTIONS: адрес {label!r} должен быть 48 символов (user-friendly)")
        out.append(CollectionSpec(category, label, address))
    return tuple(out)


def load_settings(env: dict[str, str] | None = None) -> Settings:
    e = os.environ if env is None else env
    token = e.get("BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("BOT_TOKEN не задан (см. .env.example)")
    owner_raw = e.get("OWNER_TELEGRAM_ID", "").strip()
    if not owner_raw.isdigit():
        raise ConfigError("OWNER_TELEGRAM_ID должен быть числом")
    try:
        interval = int(e.get("SCAN_INTERVAL_SECONDS", "300"))
    except ValueError as exc:
        raise ConfigError("SCAN_INTERVAL_SECONDS должен быть числом") from exc
    interval = max(interval, MIN_SCAN_INTERVAL)
    key = e.get("GETGEMS_API_KEY", "").strip()
    raw_cols = e.get("GETGEMS_COLLECTIONS", "").strip() or (DEFAULT_GETGEMS_COLLECTIONS if key else "")
    collections = parse_collections(raw_cols)
    try:
        min_iv = float(e.get("REQUEST_MIN_INTERVAL", "1.0"))
        max_pages = int(e.get("GETGEMS_MAX_PAGES", "5"))
    except ValueError as exc:
        raise ConfigError("REQUEST_MIN_INTERVAL / GETGEMS_MAX_PAGES должны быть числами") from exc
    base = e.get("APITON_BASE_URL", "").strip()
    if base and not base.startswith("https://"):
        raise ConfigError("APITON_BASE_URL должен начинаться с https://")
    return Settings(
        bot_token=token,
        owner_id=int(owner_raw),
        db_path=e.get("DB_PATH", "data/nft_bot.db").strip() or "data/nft_bot.db",
        scan_interval=interval,
        apiton_base_url=base.rstrip("/"),
        getgems_api_key=key,
        getgems_collections=collections,
        request_min_interval=max(min_iv, 0.2),  # лимит Getgems: 400 запросов / 5 минут
        getgems_max_pages=min(max(max_pages, 1), 50),
        telegram_api_base=e.get("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/"),
    )
