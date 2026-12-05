"""Stage 3: publish.

Reads one validated dataset version (never the raw store or sources) and
writes JSONL, CSV, metrics and a Markdown evidence report to a fresh output
directory, plus a publication manifest with output checksums.
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from .common import CuratorError, Store, read_jsonl, sha256_bytes, utc_now
from .metrics import compute

CSV_COLUMNS = [
    "record_id", "content_hash", "dataset_version", "schema_version", "task_id", "task_description",
    "task_category", "model_key", "model_name", "model_version", "model_provider", "run_id", "attempt",
    "recorded_at", "expected", "actual", "exact_match", "receipt_passed", "runtime_seconds", "runtime_json",
    "test_receipt_json", "provenance_repository", "provenance_commit", "source_paths", "duplicate_count",
    "evidence_complete", "evidence_flags",
]
_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False)
    text = str(value)
    # Spreadsheet formula guard; JSONL keeps the untouched value.
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def _runtime_seconds(runtime: dict | None):
    if not runtime:
        return None
    for key in ("seconds", "duration_seconds", "wall_seconds", "wall_time_seconds", "verify_duration_seconds"):
        if isinstance(runtime.get(key), (int, float)) and not isinstance(runtime.get(key), bool):
            return runtime[key]
    return None


def csv_row(r: dict) -> dict:
    model = r.get("model") or {}
    prov = (r.get("provenance") or {}).get("recorded") or {}
    return {
        "record_id": r["record_id"], "content_hash": r["content_hash"], "dataset_version": r["dataset_version"],
        "schema_version": r["schema_version"], "task_id": r["task"].get("id"),
        "task_description": r["task"].get("description"), "task_category": r["task"].get("category"),
        "model_key": r["model_key"], "model_name": model.get("name"), "model_version": model.get("version"),
        "model_provider": model.get("provider"), "run_id": r["run"].get("run_id"),
        "attempt": r["run"].get("attempt"), "recorded_at": r["run"].get("recorded_at"),
        "expected": r["expected"], "actual": r["actual"], "exact_match": r["exact_match"],
        "receipt_passed": r["receipt_passed"], "runtime_seconds": _runtime_seconds(r.get("runtime")),
        "runtime_json": r.get("runtime"), "test_receipt_json": r.get("test_receipt"),
        "provenance_repository": prov.get("repository") or prov.get("source") or prov.get("archive"),
        "provenance_commit": prov.get("commit"),
        "source_paths": ";".join(c["source_path"] for c in r["provenance"]["collection"]),
        "duplicate_count": r.get("duplicate_count", 0), "evidence_complete": r["evidence_complete"],
        "evidence_flags": ";".join(r["evidence_flags"]),
    }


def _md(value, limit: int = 160) -> str:
    if value is None:
        return "—"
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    text = text.replace("\n", " ").replace("|", "\\|").replace("`", "'")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _pct(ratio) -> str:
    if not ratio:
        return "n/a"
    return f'{ratio["value"] * 100:.1f}% ({ratio["num"]}/{ratio["den"]})'


def report(summary: dict, metrics: dict, records: list[dict], ledger: list[dict]) -> str:
    o = metrics["overall"]
    L = [
        f"# Bug2Eval evidence report — dataset {summary['dataset_version']}",
        "",
        f"Generated {utc_now()} from validated dataset `{summary['dataset_version']}` "
        f"(schema `{summary['curated_schema']}`, validated {summary['validated_at']}).",
        "",
        "Scope: benign functional regression records only. Records that matched the security content",
        "screen are excluded and never exported; only their rule names are listed below. No ingested",
        "code was executed to build this report; all results are as recorded in the source records.",
        "",
        "## Pipeline counts",
        "",
        "| Measure | Count |", "|---|---:|",
        f"| Collection entries (source files) | {summary['collection_entries']} |",
        f"| Unique raw objects (by sha256) | {summary['raw_objects']} |",
        f"| Records read | {summary['records_read']} |",
        f"| Skipped (gates / parse) | {summary['skipped']} |",
    ]
    for reason, n in summary["skipped_by_reason"].items():
        L.append(f"| &nbsp;&nbsp;skipped: `{reason}` | {n} |")
    L += [
        f"| Excluded by security content screen | {summary['excluded_security_screen']} |",
        f"| Duplicates removed (content hash) | {summary['duplicates_removed']} |",
        f"| Accepted unique records | {summary['accepted_unique']} |",
        f"| Accepted records with missing-evidence flags | {summary['records_flagged']} |",
        "",
        "## Metric definitions",
        "",
        "Correctness and exact-match reliability are separate measurements and are never combined.",
        "",
        "- **Correctness** = correct ÷ scored runs, per task + model. A run is *scored* when it has both a",
        "  recorded expected and a recorded actual result; it is *correct* when they are exactly equal as",
        "  strings (non-string values compared as canonical JSON). Unscored runs are listed, not guessed.",
        "- **Exact-match reliability** ignores the expected result. Over the r ≥ 2 recorded actual outputs",
        "  of the same task + model, with c_i runs per distinct output:",
        "  - *pairwise agreement* = Σ C(c_i,2) ÷ C(r,2) — chance two different runs gave identical output",
        "    (same statistic as `tools/exact_match_reliability.py`);",
        "  - *modal agreement* = max c_i ÷ r — share of runs equal to the most common output.",
        "- High reliability with low correctness means *consistently wrong*, not trustworthy.",
        "- These are descriptive; no iid assumption or confidence bound is claimed.",
        "",
        "## Overall",
        "",
        f"- Runs: {o['runs']} · Groups (task × model): {o['groups']} · Groups with ≥2 outputs: {o['groups_with_reliability']}",
        f"- Correctness (micro, all scored runs): {_pct(o['correctness_micro'])}",
        f"- Mean pairwise agreement over groups: "
        + (f"{o['mean_pairwise_agreement_over_groups']['value'] * 100:.1f}% ({o['mean_pairwise_agreement_over_groups']['exact']})"
           if o["mean_pairwise_agreement_over_groups"] else "n/a"),
        f"- Consistently wrong groups: {', '.join(o['consistently_wrong_groups']) or 'none'}",
        "",
        "## Per task and model",
        "",
        "| Task | Model | Runs | Correctness | Pairwise agreement | Modal agreement | Distinct outputs | Flagged runs | Note |",
        "|---|---|---:|---|---|---|---:|---:|---|",
    ]
    for g in metrics["per_group"]:
        rel = g["reliability"]
        note = "consistently wrong" if g["consistently_wrong"] else (rel["note"] or "")
        if g["unscored_runs"]:
            note = (note + "; " if note else "") + f"{g['unscored_runs']} unscored"
        L.append(f"| {_md(g['task_id'])} | {_md(g['model_key'])} | {g['runs']} | {_pct(g['correctness'])} | "
                 f"{_pct(rel['pairwise_agreement'])} | {_pct(rel['modal_agreement'])} | {rel['distinct_outputs']} | "
                 f"{g['runs_with_flags']} | {note} |")
    L += ["", "## Missing evidence", ""]
    flagged = [r for r in records if r["evidence_flags"]]
    if summary["flag_counts"]:
        L += ["| Flag | Records |", "|---|---:|"]
        L += [f"| `{k}` | {v} |" for k, v in summary["flag_counts"].items()]
        L += ["", "| Record | Task | Model | Flags |", "|---|---|---|---|"]
        L += [f"| `{r['record_id']}` | {_md(r['task'].get('id'))} | {_md(r['model_key'])} | "
              f"{', '.join('`%s`' % f for f in r['evidence_flags'])} |" for r in flagged]
    else:
        L.append("No accepted record is missing evidence.")
    L += ["", "## Exclusions and skips", "",
          "Excluded records are listed by raw object hash and matched screen rule only.", "",
          "| Decision | Raw sha256 | Locator | Reason | Rules / source |", "|---|---|---|---|---|"]
    for e in ledger:
        if e["decision"] in ("excluded", "skipped"):
            detail = ", ".join(e.get("matched_rules", [])) or ", ".join(Path(s).name for s in e.get("sources", []))
            L.append(f"| {e['decision']} | `{e['raw_sha256'][:16]}` | {_md(e.get('locator'))} | `{_md(e['reason'])}` | {_md(detail)} |")
    dups = [e for e in ledger if e["decision"] == "duplicate"]
    L += ["", f"Duplicates removed: {len(dups)}", ""]
    L += [f"- `{e['raw_sha256'][:16]}` {_md(e.get('locator'), 40)} → duplicate of `{e['duplicate_of']}`"
          + (f" ({e['note']})" if e.get("note") else "") for e in dups]
    L += ["", "## Evidence cards", ""]
    for r in records:
        model = r.get("model") or {}
        prov = r["provenance"]
        L += [
            f"### `{r['record_id']}` — {_md(r['task'].get('id'))} / {_md(r['model_key'])}",
            "",
            f"- Task: {_md(r['task'].get('description'), 400)}",
            f"- Expected: `{_md(r['expected'])}` · Actual: `{_md(r['actual'])}` · Exact match: {_md(r['exact_match'])}"
            f" · Receipt passed: {_md(r['receipt_passed'])}",
            f"- Test receipt: {_md(r.get('test_receipt'), 300)}",
            f"- Model: {_md(model or None, 200)} · Runtime: {_md(r.get('runtime'), 200)}",
            f"- Run: {_md(r['run'], 200)}",
            f"- Recorded provenance: {_md(prov.get('recorded'), 300)}",
            f"- Collected from: " + "; ".join(
                f"{_md(c['relative_path'], 80)} ({_md(c.get('locator'), 20)}, commit "
                f"{_md(((c.get('git') or {}).get('head_commit') or '')[:12] or None)})" for c in prov["collection"]),
            f"- Content hash: `{r['content_hash']}` · Flags: {', '.join(r['evidence_flags']) or 'none'}",
            "",
        ]
    return "\n".join(L) + "\n"


def publish(store: Store, version: str, out: Path) -> dict:
    src = store.validated(version)
    if not (src / "records.jsonl").exists():
        raise CuratorError(f"validated dataset {version} not found; run the validate stage first")
    out = Path(out).resolve()
    for protected in (store.raw, store.root / "collection", store.root / "validated"):
        if out == protected or protected in out.parents:
            raise CuratorError(f"publication output must not be inside {protected}")
    if out.exists() and any(out.iterdir()):
        raise CuratorError(f"output directory {out} is not empty; publications are never overwritten")
    records = list(read_jsonl(src / "records.jsonl"))
    ledger = list(read_jsonl(src / "ledger.jsonl"))
    summary = json.loads((src / "summary.json").read_text(encoding="utf-8"))
    metrics = compute(records)
    metrics["dataset_version"] = version

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for r in records:
        writer.writerow({k: _cell(v) for k, v in csv_row(r).items()})
    files = {
        "dataset.jsonl": "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in records),
        "dataset.csv": buf.getvalue(),
        "metrics.json": json.dumps(metrics, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        "EVIDENCE_REPORT.md": report(summary, metrics, records, ledger),
    }
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": "bug2eval-publication/1", "dataset_version": version, "published_at": utc_now(),
                "validated_summary_sha256": sha256_bytes((src / "summary.json").read_bytes()),
                "records": len(records), "files": {}}
    for name, text in files.items():
        data = text.encode("utf-8")
        with (out / name).open("xb") as f:
            f.write(data)
        manifest["files"][name] = {"sha256": sha256_bytes(data), "bytes": len(data)}
    with (out / "publication.json").open("x", encoding="utf-8") as f:
        f.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return {"out": str(out), "records": len(records), "overall": metrics["overall"]}
