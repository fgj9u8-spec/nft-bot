"""Адаптер apiTON — ЗАГЛУШКА с честным статусом.

Формат запросов и ответов apiTON в этом проекте пока НЕ проверен на реальном API,
поэтому поля ответа здесь намеренно не выдумываются. Когда документация/ответы будут
проверены, нужно реализовать fetch_one и включить capabilities.lookup_single.
"""
from __future__ import annotations

from ..models import Category
from .base import Capabilities, NotSupported, Source


class ApitonSource(Source):
    name = "apiton"
    categories = (Category.GIFT, Category.USERNAME, Category.NUMBER)
    capabilities = Capabilities(lookup_single=False)  # включить после проверки на реальном API

    def __init__(self, base_url: str = "") -> None:
        self.base_url = base_url
        self.status_text = (
            "адаптер не реализован: формат API не проверен"
            if base_url else "не настроен (APITON_BASE_URL пуст), формат API не проверен"
        )

    async def fetch_one(self, category: Category, key: str):
        raise NotSupported("apiton: формат ответа не проверен на реальном API")
