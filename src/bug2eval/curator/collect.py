"""Stage 1: collect.

Read-only ingest. Walks source directories (local evaluation archives or a
cloned repository), copies every candidate record file byte-for-byte into the
content-addressed ``raw/`` store and appends provenance to the collection
manifest. Nothing is parsed, interpreted or executed here, and nothing is ever
written to a source location. Git provenance is read from ``.git`` metadata
files directly; no ``git`` process is started.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import COLLECTION_SCHEMA
from .common import CuratorError, Store, append_jsonl, make_read_only, read_jsonl, sha256_bytes, utc_now

RECORD_SUFFIXES = (".json", ".jsonl")
MAX_RECORD_BYTES = 5 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".tox"}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def find_git_dir(start: Path) -> Path | None:
    for candidate in [start, *start.parents]:
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():  # worktree / submodule: "gitdir: <path>"
            text = _read_text(dot_git) or ""
            if text.startswith("gitdir:"):
                target = Path(text.split(":", 1)[1].strip())
                if not target.is_absolute():
                    target = (candidate / target).resolve()
                if target.is_dir():
                    return target
    return None


def _resolve_ref(git_dir: Path, ref: str) -> str | None:
    common = git_dir
    commondir = _read_text(git_dir / "commondir")
    if commondir:
        common = (git_dir / commondir).resolve()
    for base in (git_dir, common):
        value = _read_text(base / ref)
        if value:
            return value
    packed = _read_text(common / "packed-refs") or ""
    for line in packed.splitlines():
        parts = line.split(" ", 1)
        if len(parts) == 2 and parts[1].strip() == ref and not line.startswith(("#", "^")):
            return parts[0]
    return None


def _remote_url(git_dir: Path) -> str | None:
    common = git_dir
    commondir = _read_text(git_dir / "commondir")
    if commondir:
        common = (git_dir / commondir).resolve()
    config = _read_text(common / "config") or ""
    in_origin = False
    for raw in config.splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_origin = line.replace(" ", "") in ('[remote"origin"]',)
        elif in_origin and line.startswith("url"):
            return line.split("=", 1)[1].strip()
    return None


def git_provenance(path: Path) -> dict | None:
    """HEAD commit, branch and origin URL for the repository containing ``path``.

    Read from metadata files only. The commit is the checkout's HEAD at
    collection time; uncommitted working-tree files are not distinguished.
    """
    git_dir = find_git_dir(path)
    if git_dir is None:
        return None
    head = _read_text(git_dir / "HEAD")
    if not head:
        return None
    branch = None
    if head.startswith("ref:"):
        branch_ref = head.split(":", 1)[1].strip()
        branch = branch_ref.removeprefix("refs/heads/")
        commit = _resolve_ref(git_dir, branch_ref)
    else:
        commit = head
    return {
        "repo_root": str(git_dir.parent.resolve()) if git_dir.name == ".git" else None,
        "head_commit": commit,
        "branch": branch,
        "remote": _remote_url(git_dir),
        "note": "HEAD at collection time, read from .git metadata without running git",
    }


def iter_candidate_files(source: Path):
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() in RECORD_SUFFIXES and not path.is_symlink():
                yield path


def collect(sources: list[Path], store: Store, *, log=print) -> dict:
    """Copy candidate record files into the raw store. Returns counts."""
    store.raw.mkdir(parents=True, exist_ok=True)
    seen = set()
    if store.manifest.exists():
        seen = {(e["raw_sha256"], e["source_path"]) for e in read_jsonl(store.manifest)}
    counts = {"files_seen": 0, "files_collected": 0, "already_collected": 0, "skipped": 0, "new_raw_objects": 0}
    entries = []
    collected_at = utc_now()
    for source in sources:
        source = Path(source).resolve()
        if not source.is_dir():
            raise CuratorError(f"source is not a directory: {source}")
        store.ensure_not_inside(source)
        git = git_provenance(source)
        for path in iter_candidate_files(source):
            counts["files_seen"] += 1
            size = path.stat().st_size
            if size > MAX_RECORD_BYTES:
                counts["skipped"] += 1
                log(f"skip {path}: {size} bytes exceeds {MAX_RECORD_BYTES}")
                continue
            data = path.read_bytes()  # read-only access to the source
            sha = sha256_bytes(data)
            raw = store.raw_path(sha, path.suffix.lower())
            if raw.exists():
                if sha256_bytes(raw.read_bytes()) != sha:
                    raise CuratorError(f"raw store corruption detected at {raw}")
            else:
                raw.parent.mkdir(parents=True, exist_ok=True)
                with raw.open("xb") as f:
                    f.write(data)
                make_read_only(raw)
                counts["new_raw_objects"] += 1
            key = (sha, str(path))
            if key in seen:
                counts["already_collected"] += 1
                continue
            seen.add(key)
            counts["files_collected"] += 1
            entries.append({
                "schema": COLLECTION_SCHEMA,
                "raw_sha256": sha,
                "raw_path": str(raw.relative_to(store.root)),
                "bytes": size,
                "source_root": str(source),
                "source_path": str(path),
                "relative_path": path.relative_to(source).as_posix(),
                "source_mtime_ns": path.stat().st_mtime_ns,
                "collected_at": collected_at,
                "git": git,
            })
    append_jsonl(store.manifest, entries)
    return counts
