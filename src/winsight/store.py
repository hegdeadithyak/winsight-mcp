"""Saving winsight's JSON files (recipes, the transition map, routes, the screen graph, shadow state)."""

from __future__ import annotations

import json
from pathlib import Path


def save_json(path: Path, data, indent: int | None = 1) -> None:
    """Write data as JSON through a temporary file, then swap it in, so a crash mid-write never
    leaves a half-written file behind (the old one stays until the new one is complete)."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
