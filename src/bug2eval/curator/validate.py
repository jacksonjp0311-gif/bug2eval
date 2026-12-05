"""Stage 2: validate.

Reads only the immutable raw store and collection manifest. Parses records as
JSON data (``json.loads`` only), applies the authorization/completion gates and
the content screen, normalizes accepted records to the curated schema, flags
missing evidence and deduplicates by the hash of normalized content. Writes a
new, never-overwritten dataset version under ``validated/<version>/``.
"""
from __future__ import annotations

import json
import re
from collections import Counter, OrderedDict
from pathlib import Path
from typing import Any

from . import CURATED_SCHEMA, CURATED_SCHEMA_VERSION, INPUT_SCHEMA
from .common import CuratorError, Store, canonical_json, content_hash, read_jsonl, sha256_bytes, utc_now, write_json_new, write_jsonl
from .screen import screen

COMPLETED_STATUSES = {"completed", "complete", "done", "finished"}
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RUN_RECEIPT_FORMAT = "bug2eval-run-receipt/1.0"

EVIDENCE_FLAGS = (
    "missing_task_description",
    "missing_expected_result",
    "missing_actual_result",
    "missing_test_receipt",
    "missing_model_metadata",
    "missing_runtime",
    "missing_provenance",
    "missing_run_id",
)


def _first(d: dict, *keys):
    for k in keys:
        if k in d and d[k] not in (None, "", {}, []):
            return d[k]
    return None


def _as_text(value: Any) -> str | None:
    """Recorded results are compared as literal strings; non-strings use canonical JSON."""
    if value is None:
        return None
    return value if isinstance(value, str) else canonical_json(value)


def _dict_or_none(value: Any) -> dict | None:
    return value if isinstance(value, dict) and value else None


def is_run_receipt(rec: dict) -> bool:
    return "case_id" in rec and isinstance(rec.get("after_verify"), dict) and rec.get("schema_version") == "1.0"


def gate(rec: dict, raw_sha: str, authorized_hashes: set[str]) -> str | None:
    """Return a skip reason, or None if the record is authorized and completed."""
    auth = rec.get("authorization")
    authorized = rec.get("authorized") is True or (isinstance(auth, dict) and auth.get("authorized") is True)
    if not authorized and raw_sha not in authorized_hashes:
        return "not_authorized"
    if is_run_receipt(rec):
        av = rec["after_verify"]
        if av.get("exit_code") is None or av.get("timed_out"):
            return "not_completed"
        agent = rec.get("agent")
        if isinstance(agent, dict) and agent.get("timed_out"):
            return "not_completed"
        return None
    status = rec.get("status")
    if not isinstance(status, str) or status.strip().lower() not in COMPLETED_STATUSES:
        return "not_completed"
    return None


def extract(rec: dict) -> dict:
    """Map a supported input record onto curated content fields (no flags yet)."""
    if is_run_receipt(rec):
        av = rec["after_verify"]
        task = {"id": str(rec["case_id"]), "description": rec.get("title"), "category": "functional-regression"}
        expected = "pass"
        actual = "pass" if rec.get("passed") is True else "fail" if rec.get("passed") is False else None
        receipt = {"after_verify": av, "before_verify": rec.get("before_verify"),
                   "verifier_integrity": rec.get("verifier_integrity"), "passed": rec.get("passed")}
        runtime = _dict_or_none(rec.get("runtime"))
        if runtime is None and av.get("duration_seconds") is not None:
            runtime = {"verify_duration_seconds": av.get("duration_seconds")}
        return {
            "source_format": RUN_RECEIPT_FORMAT,
            "source_record_id": rec.get("record_id"),
            "task": task,
            "run": {"run_id": rec.get("run_id") or rec.get("created_at"), "attempt": rec.get("attempt"),
                    "recorded_at": rec.get("created_at")},
            "expected": expected, "actual": actual,
            "test_receipt": receipt,
            "model": _dict_or_none(rec.get("model")),
            "runtime": runtime,
            "recorded_provenance": _dict_or_none(rec.get("provenance")),
        }
    task_raw = rec.get("task") if isinstance(rec.get("task"), dict) else {}
    result = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    run_raw = rec.get("run") if isinstance(rec.get("run"), dict) else {}
    task = {
        "id": _first(task_raw, "id", "task_id") or rec.get("task_id"),
        "description": _first(task_raw, "description", "prompt", "statement") or rec.get("task_description"),
        "category": _first(task_raw, "category") or rec.get("category"),
    }
    expected = _first(rec, "expected", "expected_result", "expected_output")
    if expected is None:
        expected = _first(result, "expected", "expected_result", "expected_output")
    actual = _first(rec, "actual", "actual_result", "actual_output")
    if actual is None:
        actual = _first(result, "actual", "actual_result", "actual_output")
    return {
        "source_format": rec.get("record_type") or INPUT_SCHEMA,
        "source_record_id": rec.get("record_id"),
        "task": task,
        "run": {"run_id": _first(run_raw, "run_id", "id") or rec.get("run_id"),
                "attempt": _first(run_raw, "attempt") or rec.get("attempt"),
                "recorded_at": _first(run_raw, "recorded_at", "completed_at") or rec.get("recorded_at")},
        "expected": _as_text(expected), "actual": _as_text(actual),
        "test_receipt": _dict_or_none(rec.get("test_receipt")),
        "model": _dict_or_none(rec.get("model")),
        "runtime": _dict_or_none(rec.get("runtime")),
        "recorded_provenance": _dict_or_none(rec.get("provenance")),
    }


def evidence_flags(c: dict) -> list[str]:
    flags = []
    if not c["task"].get("description"):
        flags.append("missing_task_description")
    if c["expected"] is None:
        flags.append("missing_expected_result")
    if c["actual"] is None:
        flags.append("missing_actual_result")
    if not c["test_receipt"]:
        flags.append("missing_test_receipt")
    if not c["model"] or not c["model"].get("name"):
        flags.append("missing_model_metadata")
    if not c["runtime"]:
        flags.append("missing_runtime")
    prov = c["recorded_provenance"] or {}
    if not _first(prov, "repository", "source", "archive", "origin"):
        flags.append("missing_provenance")
    if not c["run"].get("run_id"):
        flags.append("missing_run_id")
    return flags


def receipt_passed(receipt: dict | None) -> bool | None:
    if not receipt:
        return None
    if isinstance(receipt.get("passed"), bool):
        return receipt["passed"]
    if isinstance(receipt.get("exit_code"), int):
        return receipt["exit_code"] == 0
    return None


def normalize(c: dict, version: str) -> dict:
    hashed = {k: c[k] for k in ("task", "run", "expected", "actual", "test_receipt", "model", "runtime", "recorded_provenance")}
    h = content_hash(hashed)
    flags = evidence_flags(c)
    exact = None if c["expected"] is None or c["actual"] is None else c["expected"] == c["actual"]
    rp = receipt_passed(c["test_receipt"])
    if exact is not None and rp is not None and rp != exact:
        flags.append("receipt_disagrees_with_exact_match")
    model = c["model"] or {}
    return {
        "schema": CURATED_SCHEMA,
        "schema_version": CURATED_SCHEMA_VERSION,
        "dataset_version": version,
        "record_id": "b2e-" + h[:16],
        "content_hash": h,
        "source_format": c["source_format"],
        "source_record_id": c["source_record_id"],
        "task": c["task"],
        "run": c["run"],
        "model_key": "{}@{}".format(model.get("name") or "unknown", model.get("version") or "unversioned"),
        "expected": c["expected"],
        "actual": c["actual"],
        "exact_match": exact,
        "receipt_passed": rp,
        "test_receipt": c["test_receipt"],
        "model": c["model"],
        "runtime": c["runtime"],
        "provenance": {"recorded": c["recorded_provenance"], "collection": []},
        "evidence_flags": flags,
        "evidence_complete": not any(f in EVIDENCE_FLAGS for f in flags),
    }


def _load_records(raw: Path) -> list[tuple[str | None, Any, str | None]]:
    """Parse a raw object into (locator, record, error) tuples. Data only."""
    text = raw.read_bytes().decode("utf-8", errors="strict")
    out = []
    if raw.suffix == ".jsonl":
        for i, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    out.append((f"line {i}", json.loads(line), None))
                except json.JSONDecodeError as e:
                    out.append((f"line {i}", None, f"json_error: {e.msg}"))
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            return [(None, None, f"json_error: {e.msg}")]
        if isinstance(data, list):
            out.extend((f"item {i}", r, None) for i, r in enumerate(data))
        elif isinstance(data, dict) and isinstance(data.get("records"), list):
            out.extend((f"records[{i}]", r, None) for i, r in enumerate(data["records"]))
        else:
            out.append((None, data, None))
    return out


def load_authorizations(path: Path | None) -> set[str]:
    """Out-of-band authorization: a JSON file listing raw sha256 values.

    Lets an owner authorize existing records (e.g. Bug2Eval run receipts)
    without editing the originals. Format: {"authorized_raw_sha256": [...]}.
    """
    if path is None:
        return set()
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    values = data.get("authorized_raw_sha256", []) if isinstance(data, dict) else []
    return {v for v in values if isinstance(v, str)}


def validate(store: Store, version: str, *, authorizations: Path | None = None, log=print) -> dict:
    if not VERSION_RE.match(version):
        raise CuratorError("dataset version must match " + VERSION_RE.pattern)
    if not store.manifest.exists():
        raise CuratorError("no collection manifest; run the collect stage first")
    out_dir = store.validated(version)
    if out_dir.exists():
        raise CuratorError(f"dataset version {version} already exists; versions are immutable")
    authorized = load_authorizations(authorizations)

    # Group collection entries by raw object; each raw object is parsed once.
    by_raw: "OrderedDict[str, list[dict]]" = OrderedDict()
    for entry in read_jsonl(store.manifest):
        by_raw.setdefault(entry["raw_sha256"], []).append(entry)

    ledger: list[dict] = []
    accepted: "OrderedDict[str, dict]" = OrderedDict()
    counts = Counter()
    for raw_sha, entries in by_raw.items():
        raw = store.root / entries[0]["raw_path"]
        data = raw.read_bytes()
        if sha256_bytes(data) != raw_sha:
            raise CuratorError(f"raw object {raw} does not match its sha256")
        sources = [e["source_path"] for e in entries]
        try:
            parsed = _load_records(raw)
        except UnicodeDecodeError:
            parsed = [(None, None, "not_utf8")]
        for locator, rec, error in parsed:
            counts["records_read"] += 1
            base = {"raw_sha256": raw_sha, "locator": locator, "sources": sources}
            if error or not isinstance(rec, dict):
                counts["skipped"] += 1
                reason = error or "not_a_json_object"
                counts["skipped:" + reason.split(":")[0]] += 1
                ledger.append({**base, "decision": "skipped", "reason": reason})
                log(f"skip {raw_sha[:12]} {locator or ''}: {reason}")
                continue
            reason = gate(rec, raw_sha, authorized)
            if reason:
                counts["skipped"] += 1
                counts["skipped:" + reason] += 1
                ledger.append({**base, "decision": "skipped", "reason": reason, "source_record_id": rec.get("record_id")})
                log(f"skip {raw_sha[:12]} {locator or ''}: {reason}")
                continue
            hits = screen(rec)
            if hits:
                counts["excluded"] += 1
                ledger.append({**base, "decision": "excluded", "reason": "security_content_screen",
                               "matched_rules": hits, "source_record_id": rec.get("record_id")})
                log(f"exclude {raw_sha[:12]} {locator or ''}: content screen ({', '.join(hits)})")
                continue
            norm = normalize(extract(rec), version)
            collection = [{"raw_sha256": raw_sha, "locator": locator, "source_path": e["source_path"],
                           "relative_path": e["relative_path"], "collected_at": e["collected_at"],
                           "git": e.get("git")} for e in entries]
            h = norm["content_hash"]
            if h in accepted:
                counts["duplicates"] += len(entries)
                accepted[h]["provenance"]["collection"].extend(collection)
                accepted[h]["duplicate_count"] += len(entries)
                ledger.append({**base, "decision": "duplicate", "duplicate_of": accepted[h]["record_id"],
                               "content_hash": h})
                continue
            # Byte-identical copies at several source paths share one raw object;
            # they are counted as duplicates of the first source path.
            norm["provenance"]["collection"] = collection
            norm["duplicate_count"] = len(entries) - 1
            counts["duplicates"] += len(entries) - 1
            for dup in entries[1:]:
                ledger.append({"raw_sha256": raw_sha, "locator": locator, "sources": [dup["source_path"]],
                               "decision": "duplicate", "duplicate_of": norm["record_id"], "content_hash": h,
                               "note": "byte-identical copy"})
            accepted[h] = norm
            ledger.append({**base, "decision": "accepted", "record_id": norm["record_id"], "content_hash": h,
                           "evidence_flags": norm["evidence_flags"]})

    records = list(accepted.values())
    flag_counts = Counter(f for r in records for f in r["evidence_flags"])
    summary = {
        "schema": "bug2eval-validation-summary/1",
        "curated_schema": CURATED_SCHEMA,
        "dataset_version": version,
        "validated_at": utc_now(),
        "raw_objects": len(by_raw),
        "collection_entries": sum(len(v) for v in by_raw.values()),
        "records_read": counts["records_read"],
        "accepted_unique": len(records),
        "duplicates_removed": counts["duplicates"],
        "skipped": counts["skipped"],
        "skipped_by_reason": {k.split(":", 1)[1]: v for k, v in sorted(counts.items()) if k.startswith("skipped:")},
        "excluded_security_screen": counts["excluded"],
        "records_flagged": sum(1 for r in records if not r["evidence_complete"]),
        "flag_counts": dict(sorted(flag_counts.items())),
        "authorization_file_used": bool(authorizations),
    }
    out_dir.mkdir(parents=True)
    write_jsonl(out_dir / "records.jsonl", records)
    write_jsonl(out_dir / "ledger.jsonl", ledger)
    write_json_new(out_dir / "summary.json", summary)
    return summary
