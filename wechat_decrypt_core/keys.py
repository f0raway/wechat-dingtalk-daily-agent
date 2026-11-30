from __future__ import annotations

import json
import os
import posixpath
from pathlib import Path
from typing import Any


KeyMap = dict[str, dict[str, Any]]


def strip_key_metadata(keys: dict[str, Any]) -> KeyMap:
    return {k: v for k, v in keys.items() if not k.startswith("_")}


def load_keys(path: str | os.PathLike[str]) -> KeyMap:
    with Path(path).open("r", encoding="utf-8") as f:
        return strip_key_metadata(json.load(f))


def dump_keys(keys: dict[str, Any], path: str | os.PathLike[str]) -> None:
    target = Path(path)
    if target.parent != Path("."):
        target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as f:
        json.dump(keys, f, indent=2, ensure_ascii=False)


def _is_safe_rel_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return ".." not in posixpath.normpath(normalized).split("/")


def key_path_variants(rel_path: str) -> list[str]:
    normalized = rel_path.replace("\\", "/")
    variants = [
        rel_path,
        normalized,
        normalized.replace("/", "\\"),
        normalized.replace("/", os.sep),
    ]
    return list(dict.fromkeys(variants))


def get_key_info(keys: dict[str, Any], rel_path: str) -> dict[str, Any] | None:
    if not _is_safe_rel_path(rel_path):
        return None
    for candidate in key_path_variants(rel_path):
        item = keys.get(candidate)
        if item is not None and not candidate.startswith("_"):
            return item
    return None
