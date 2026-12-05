"""Shared helpers: hashing, canonical JSON, store layout. Data only, no execution."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


class CuratorError(Exception):
    """Raised for stage-ordering or store-integrity problems."""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> str:
    """Deterministic JSON used for content hashing and exact-match comparison."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode("utf-8"))


def read_jsonl(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def append_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")


def write_jsonl(path: Path, rows: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("x", encoding="utf-8") as f:  # never overwrite
        for row in rows:
            f.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
            n += 1
    return n


def write_json_new(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def make_read_only(path: Path) -> None:
    try:
        os.chmod(path, 0o444)
    except OSError:  # pragma: no cover - filesystem without chmod support
        pass


class Store:
    """Curation store layout. Each stage owns its own subdirectory.

    raw/          immutable content-addressed originals (collect)
    collection/   manifest.jsonl provenance ledger        (collect)
    validated/V/  normalized dataset version V            (validate)
    """

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def manifest(self) -> Path:
        return self.root / "collection" / "manifest.jsonl"

    def raw_path(self, sha: str, suffix: str) -> Path:
        return self.raw / sha[:2] / f"{sha}{suffix}"

    def validated(self, version: str) -> Path:
        return self.root / "validated" / version

    def ensure_not_inside(self, source: Path) -> None:
        source = Path(source).resolve()
        if source == self.root or source in self.root.parents or self.root in source.parents:
            raise CuratorError(f"store {self.root} and source {source} must not overlap")
