"""Точка входа: python run.py"""
from __future__ import annotations

import asyncio
import logging

from app.bot import Bot, TelegramClient
from app.config import ConfigError, load_dotenv, load_settings
from app.scheduler import run_forever
from app.sources.registry import build_sources
from app.storage import Storage


async def main() -> None:
    load_dotenv()
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise SystemExit(f"Ошибка конфигурации: {exc}")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    storage = Storage(settings.db_path)
    sources = build_sources(settings)
    client = TelegramClient(settings.bot_token, settings.telegram_api_base)
    bot = Bot(settings, storage, sources, client)
    try:
        await asyncio.gather(
            bot.poll_forever(),
            run_forever(storage, sources, bot.notify_owner, settings.scan_interval),
        )
    finally:
        storage.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
