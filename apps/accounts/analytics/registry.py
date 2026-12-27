from __future__ import annotations

from typing import Callable, Dict

from .timeframe import TimeWindow

ProviderFn = Callable[[TimeWindow], dict]

_REGISTRY: Dict[str, ProviderFn] = {}


def register_provider(name: str, fn: ProviderFn) -> None:
    _REGISTRY[name] = fn


def get_registered_sections() -> list[str]:
    return list(_REGISTRY.keys())


def run_provider(name: str, window: TimeWindow) -> dict:
    fn = _REGISTRY.get(name)
    if not fn:
        raise KeyError(f"Unknown analytics section: {name}")
    return fn(window)
