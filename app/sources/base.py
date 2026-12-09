"""Базовый интерфейс источника данных.

Три разные возможности (наличие одной не означает наличия остальных):
  lookup_single — данные об одном известном объекте;
  list_active   — полный список активных объявлений (массовое сканирование);
  stream_new    — поток новых объявлений в реальном времени.
"""
from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field

from ..models import Category, Listing


class SourceError(Exception):
    """Источник временно недоступен или вернул неожиданный ответ."""


class SourceAuthError(SourceError):
    """Ключ отсутствует/недействителен/нет прав. Повторять бессмысленно до исправления."""


class NotSupported(SourceError):
    """Источник не поддерживает запрошенную возможность."""


@dataclass(frozen=True)
class Capabilities:
    lookup_single: bool = False
    list_active: bool = False
    stream_new: bool = False


@dataclass
class ScanResult:
    category: Category
    scope: str                    # например "getgems:usernames"
    listings: list[Listing] = field(default_factory=list)
    complete: bool = True         # True только если получен ПОЛНЫЙ список активных
    error: str | None = None


class Source(ABC):
    name: str = "base"
    capabilities: Capabilities = Capabilities()
    categories: tuple[Category, ...] = ()
    status_text: str = "не подключён"  # честный статус для /status

    async def fetch_one(self, category: Category, key: str) -> Listing | None:
        raise NotSupported(f"{self.name}: точечные запросы не поддерживаются")

    async def scan(self) -> list[ScanResult]:
        raise NotSupported(f"{self.name}: массовое сканирование не поддерживается")
