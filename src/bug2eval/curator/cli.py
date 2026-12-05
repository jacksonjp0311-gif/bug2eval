"""bug2eval-curate: collect -> validate -> publish (each stage runs separately)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .collect import collect
from .common import CuratorError, Store
from .publish import publish
from .validate import validate


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bug2eval-curate", description=__doc__)
    p.add_argument("--json", action="store_true", help="print machine-readable results")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("collect", help="read-only ingest into the immutable raw store")
    c.add_argument("--store", required=True, type=Path, help="curation store directory")
    c.add_argument("--source", required=True, action="append", type=Path,
                   help="evaluation archive directory or cloned repository (repeatable); never written to")

    v = sub.add_parser("validate", help="gate, screen, normalize, flag and dedupe into a new dataset version")
    v.add_argument("--store", required=True, type=Path)
    v.add_argument("--dataset-version", required=True, help="immutable dataset version label, e.g. 2026.12.05")
    v.add_argument("--authorizations", type=Path,
                   help='optional JSON {"authorized_raw_sha256": [...]} authorizing records without editing them')

    b = sub.add_parser("publish", help="export JSONL, CSV, metrics and the evidence report")
    b.add_argument("--store", required=True, type=Path)
    b.add_argument("--dataset-version", required=True)
    b.add_argument("--out", required=True, type=Path, help="new or empty output directory")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = Store(args.store)
    quiet = args.json
    log = (lambda *_: None) if quiet else (lambda msg: print(msg, file=sys.stderr))
    try:
        if args.command == "collect":
            result = collect(args.source, store, log=log)
        elif args.command == "validate":
            result = validate(store, args.dataset_version, authorizations=args.authorizations, log=log)
        else:
            result = publish(store, args.dataset_version, args.out)
    except CuratorError as e:
        print(json.dumps({"error": str(e)}) if quiet else f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
