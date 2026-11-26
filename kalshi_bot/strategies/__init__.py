"""Shadow strategies. `build_strategies` turns the [[strategy]] blocks of config.toml into objects."""
from __future__ import annotations

from typing import Any

from ..core import Strategy
from .base import REQUIRED_META, BaseStrategy, Signal
from .controls import FavoriteTaker, RandomTaker
from .fv_maker import FvMaker
from .fv_taker import FvTaker

KINDS: dict[str, type[BaseStrategy]] = {
    FvTaker.kind: FvTaker,
    FvMaker.kind: FvMaker,
    RandomTaker.kind: RandomTaker,
    FavoriteTaker.kind: FavoriteTaker,
}


def build_strategies(cfg_list: list[dict[str, Any]]) -> list[Strategy]:
    """One strategy per enabled config block: {name, kind, version, enabled, params}.

    Raises ValueError on an unknown kind, a duplicate name or an unknown param, so a typo in
    config.toml fails at startup instead of silently running with defaults.
    """
    out: list[Strategy] = []
    seen: set[str] = set()
    for cfg in cfg_list:
        if not cfg.get("enabled", True):
            continue
        name, kind = cfg["name"], cfg["kind"]
        if kind not in KINDS:
            raise ValueError(f"strategy {name!r}: unknown kind {kind!r}; known: {sorted(KINDS)}")
        if name in seen:
            raise ValueError(f"duplicate strategy name {name!r}")
        seen.add(name)
        out.append(KINDS[kind](name=name, version=str(cfg.get("version", "1")),
                               params=cfg.get("params") or {}))
    return out


__all__ = ["KINDS", "REQUIRED_META", "BaseStrategy", "Signal", "FvTaker", "FvMaker",
           "RandomTaker", "FavoriteTaker", "build_strategies"]
