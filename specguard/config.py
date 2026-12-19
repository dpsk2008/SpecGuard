"""Repository configuration loader for .specguard.json."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set


@dataclass(frozen=True)
class SpecGuardConfig:
    """Configuration loaded from .specguard.json in a repository root."""

    accept: Set[str] = field(default_factory=set)


def load_config(repo_path: str | Path | None) -> SpecGuardConfig:
    """Load .specguard.json if present; return empty config otherwise."""
    if repo_path is None:
        return SpecGuardConfig()
    cfg_path = Path(repo_path) / ".specguard.json"
    if not cfg_path.exists():
        return SpecGuardConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return SpecGuardConfig()
    accept_raw = raw.get("accept", [])
    if not isinstance(accept_raw, list):
        return SpecGuardConfig()
    return SpecGuardConfig(accept={str(item) for item in accept_raw})
