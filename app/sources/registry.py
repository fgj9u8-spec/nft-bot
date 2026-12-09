"""Реестр источников и их реальный статус. Ничего не заявляется подключённым без проверки."""
from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from ..http import JsonHttp
from .apiton import ApitonSource
from .base import Source
from .getgems import GetgemsSource


@dataclass(frozen=True)
class PlannedSource:
    name: str
    status: str


# Источники без адаптера: фиксируем реальное состояние и точку подключения.
PLANNED = (
    PlannedSource("telegram", "Bot API не даёт доступа к resale gifts; пользовательскую сессию не используем"),
    PlannedSource("fragment", "не подключён: подтверждённого официального публичного API нет, "
                              "неофициальные эндпоинты не используем"),
    PlannedSource("playerok", "не подключён: название, адрес и API не проверены"),
)


def build_sources(settings: Settings) -> list[Source]:
    http = JsonHttp(min_interval=settings.request_min_interval, timeout=20.0, retries=3, backoff=2.0)
    return [
        GetgemsSource(settings.getgems_api_key, settings.getgems_collections, http,
                      max_pages=settings.getgems_max_pages),
        ApitonSource(settings.apiton_base_url),
    ]
