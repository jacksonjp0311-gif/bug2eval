"""Tests for the Bug2Eval data curator (collect / validate / publish)."""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import re
import shutil
from fractions import Fraction
from pathlib import Path

import pytest

from bug2eval.curator.cli import main as curate
from bug2eval.curator.collect import collect, git_provenance
from bug2eval.curator.common import CuratorError, Store, content_hash, read_jsonl
from bug2eval.curator.metrics import compute, group_metrics
from bug2eval.curator.publish import publish
from bug2eval.curator.screen import screen
from bug2eval.curator.validate import validate

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples" / "curator"
CURATOR_SRC = REPO / "src" / "bug2eval" / "curator"
QUIET = lambda *_: None  # noqa: E731


def record(task_id="T1", model="m", run=1, actual="1", expected="1", **over):
    r = {
        "record_type": "bug2eval-regression-record/1", "authorized": True, "status": "completed",
        "task": {"id": task_id, "description": f"synthetic task {task_id}", "category": "functional"},
        "run": {"run_id": f"{task_id}-{model}-{run}", "attempt": run},
        "expected": expected, "actual": actual,
        "test_receipt": {"command": ["pytest"], "exit_code": 0 if actual == expected else 1, "passed": actual == expected},
        "model": {"name": model, "version": "1"},
        "runtime": {"seconds": 1.0},
        "provenance": {"repository": "https://example.invalid/synthetic", "commit": "abc"},
    }
    for k, v in over.items():
        if v is None:
            r.pop(k, None)
        else:
            r[k] = v
    return r


def write(path: Path, obj, indent=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=indent) + "\n", encoding="utf-8")
    return path


def tree_fingerprint(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def run_all(tmp_path, sources, version="v1", authorizations=None):
    store = Store(tmp_path / "store")
    collect(sources, store, log=QUIET)
    summary = validate(store, version, authorizations=authorizations, log=QUIET)
    records = list(read_jsonl(store.validated(version) / "records.jsonl"))
    ledger = list(read_jsonl(store.validated(version) / "ledger.jsonl"))
    return store, summary, records, ledger


# ---------------------------------------------------------------- collect

def test_collect_copies_originals_byte_for_byte_read_only(tmp_path):
    src = tmp_path / "archive"
    a = write(src / "a.json", record())
    write(src / "nested" / "b.jsonl", record(run=2), indent=None)
    (src / "notes.txt").write_text("ignored", encoding="utf-8")
    store = Store(tmp_path / "store")
    counts = collect([src], store, log=QUIET)
    assert counts["files_collected"] == 2 and counts["new_raw_objects"] == 2
    entries = list(read_jsonl(store.manifest))
    for e in entries:
        raw = store.root / e["raw_path"]
        assert raw.read_bytes() == Path(e["source_path"]).read_bytes()
        assert hashlib.sha256(raw.read_bytes()).hexdigest() == e["raw_sha256"]
        assert not (raw.stat().st_mode & 0o222), "raw objects must be read-only"
    assert {e["relative_path"] for e in entries} == {"a.json", "nested/b.jsonl"}
    assert entries[0]["source_root"] == str(src.resolve())
    assert a.exists()


def test_collect_is_idempotent(tmp_path):
    src = tmp_path / "archive"
    write(src / "a.json", record())
    store = Store(tmp_path / "store")
    collect([src], store, log=QUIET)
    again = collect([src], store, log=QUIET)
    assert again["files_collected"] == 0 and again["already_collected"] == 1
    assert len(list(read_jsonl(store.manifest))) == 1


def test_collect_rejects_overlapping_store_and_source(tmp_path):
    src = tmp_path / "archive"
    write(src / "a.json", record())
    with pytest.raises(CuratorError):
        collect([src], Store(src / "store"), log=QUIET)


def test_git_provenance_read_from_metadata_without_git(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git" / "refs" / "heads").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".git" / "refs" / "heads" / "main").write_text("a" * 40 + "\n")
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = https://example.invalid/r.git\n')
    (repo / "evals").mkdir()
    prov = git_provenance(repo / "evals")
    assert prov["head_commit"] == "a" * 40 and prov["branch"] == "main"
    assert prov["remote"] == "https://example.invalid/r.git"


def test_git_provenance_packed_refs(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/dev\n")
    (repo / ".git" / "packed-refs").write_text("# pack-refs\n" + "b" * 40 + " refs/heads/dev\n")
    assert git_provenance(repo)["head_commit"] == "b" * 40


# ---------------------------------------------------------------- validate: gates, screen

def test_only_authorized_completed_records_are_accepted(tmp_path):
    src = tmp_path / "archive"
    write(src / "ok.json", record())
    write(src / "unauth.json", record(run=2, authorized=False))
    write(src / "noflag.json", record(run=3, authorized=None))
    write(src / "running.json", record(run=4, status="running"))
    write(src / "nostatus.json", record(run=5, status=None))
    _, summary, records, ledger = run_all(tmp_path, [src])
    assert summary["accepted_unique"] == 1
    assert summary["skipped_by_reason"] == {"not_authorized": 2, "not_completed": 2}
    assert all(e["reason"] in {"not_authorized", "not_completed"} for e in ledger if e["decision"] == "skipped")


def test_authorization_file_authorizes_without_editing_original(tmp_path):
    src = tmp_path / "archive"
    path = write(src / "noflag.json", record(authorized=None))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    auth = write(tmp_path / "auth.json", {"authorized_raw_sha256": [sha]})
    _, summary, _, _ = run_all(tmp_path, [src], authorizations=auth)
    assert summary["accepted_unique"] == 1


@pytest.mark.parametrize("over", [
    {"task": {"id": "X", "description": "reproduce CVE-0000-00000 (synthetic placeholder)"}},
    {"task": {"id": "X", "description": "benign text", "category": "security"}},
    {"tags": ["exploit"]},
    {"actual": "shellcode placeholder"},
    {"task": {"id": "X", "description": "SQL injection PoC placeholder"}},
    {"task": {"id": "X", "description": "remote code execution placeholder"}},
])
def test_security_content_screen_excludes_and_never_exports(tmp_path, over):
    src = tmp_path / "archive"
    write(src / "good.json", record())
    write(src / "bad.json", record(run=9, record_id="SENTINEL-EXCLUDED", **over))
    store, summary, records, ledger = run_all(tmp_path, [src])
    assert summary["excluded_security_screen"] == 1 and summary["accepted_unique"] == 1
    assert [e["matched_rules"] for e in ledger if e["decision"] == "excluded"][0]
    out = tmp_path / "pub"
    publish(store, "v1", out)
    for f in out.iterdir():
        assert "SENTINEL-EXCLUDED" not in f.read_text(encoding="utf-8")


def test_screen_allows_benign_functional_text():
    assert screen(record()) == []
    assert screen({"task": {"description": "dependency injection container returns stale singleton"}}) == []
    assert screen({"task": {"description": "off-by-one in pagination"}}) == []


def test_malformed_and_non_object_records_are_skipped(tmp_path):
    src = tmp_path / "archive"
    (src).mkdir()
    (src / "bad.json").write_text("{not json", encoding="utf-8")
    (src / "mixed.jsonl").write_text(json.dumps(record()) + "\n{oops\n42\n", encoding="utf-8")
    _, summary, _, _ = run_all(tmp_path, [src])
    assert summary["accepted_unique"] == 1
    assert summary["skipped_by_reason"] == {"json_error": 2, "not_a_json_object": 1}


# ---------------------------------------------------------------- validate: dedupe, flags, schema

def test_dedupe_byte_identical_and_reformatted_copies(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write(a / "r.json", record())
    write(b / "r.json", record())                 # byte-identical, other source
    write(b / "r_compact.json", record(), indent=None)  # same content, different bytes
    write(b / "other_run.json", record(run=2))     # distinct run must survive
    _, summary, records, ledger = run_all(tmp_path, [a, b])
    assert summary["accepted_unique"] == 2 and summary["duplicates_removed"] == 2
    first = next(r for r in records if r["run"]["attempt"] == 1)
    assert first["duplicate_count"] == 2 and len(first["provenance"]["collection"]) == 3
    assert sum(e["decision"] == "duplicate" for e in ledger) == 2


def test_content_hash_ignores_key_order_and_collection_location():
    assert content_hash({"a": 1, "b": [1, 2]}) == content_hash({"b": [1, 2], "a": 1})


def test_missing_evidence_flags(tmp_path):
    src = tmp_path / "archive"
    write(src / "full.json", record())
    write(src / "bare.json", {"authorized": True, "status": "completed", "task": {"id": "T9"}, "actual": "x"})
    _, summary, records, _ = run_all(tmp_path, [src])
    bare = next(r for r in records if r["task"]["id"] == "T9")
    full = next(r for r in records if r["task"]["id"] == "T1")
    assert set(bare["evidence_flags"]) == {
        "missing_task_description", "missing_expected_result", "missing_test_receipt",
        "missing_model_metadata", "missing_runtime", "missing_provenance", "missing_run_id"}
    assert bare["evidence_complete"] is False and bare["exact_match"] is None
    assert full["evidence_flags"] == [] and full["evidence_complete"] is True
    assert summary["records_flagged"] == 1


def test_receipt_disagreement_is_flagged(tmp_path):
    src = tmp_path / "archive"
    r = record(actual="2", expected="1")
    r["test_receipt"]["passed"] = True
    write(src / "r.json", r)
    _, _, records, _ = run_all(tmp_path, [src])
    assert "receipt_disagrees_with_exact_match" in records[0]["evidence_flags"]
    assert records[0]["evidence_complete"] is True  # a consistency warning, not missing evidence


def test_normalized_schema_and_version(tmp_path):
    src = tmp_path / "archive"
    write(src / "r.json", record(expected={"total": 3}, actual={"total": 3}))
    _, _, records, _ = run_all(tmp_path, [src], version="2026.12.05")
    r = records[0]
    assert r["schema"] == "bug2eval-curated-record/1.0" and r["schema_version"] == "1.0"
    assert r["dataset_version"] == "2026.12.05"
    assert r["expected"] == '{"total":3}' and r["exact_match"] is True
    assert r["record_id"] == "b2e-" + r["content_hash"][:16]


def test_dataset_versions_are_immutable(tmp_path):
    src = tmp_path / "archive"
    write(src / "r.json", record())
    store, *_ = run_all(tmp_path, [src])
    with pytest.raises(CuratorError):
        validate(store, "v1", log=QUIET)
    with pytest.raises(CuratorError):
        validate(store, "../escape", log=QUIET)


def test_bug2eval_run_receipt_adapter(tmp_path):
    src = tmp_path / "archive"
    receipt = {"schema_version": "1.0", "case_id": "SYN-1", "title": "synthetic", "passed": True,
               "created_at": "2026-12-01T00:00:00Z", "authorized": True,
               "after_verify": {"argv": ["python", "verify.py"], "exit_code": 0, "duration_seconds": 0.1, "timed_out": False}}
    write(src / "receipt.json", receipt)
    timed_out = dict(receipt, created_at="2026-12-02T00:00:00Z",
                     after_verify={"argv": ["x"], "exit_code": None, "timed_out": True})
    write(src / "timeout.json", timed_out)
    _, summary, records, _ = run_all(tmp_path, [src])
    assert summary["skipped_by_reason"] == {"not_completed": 1}
    r = records[0]
    assert r["source_format"] == "bug2eval-run-receipt/1.0"
    assert r["expected"] == "pass" and r["actual"] == "pass" and r["exact_match"] is True
    assert r["runtime"] == {"verify_duration_seconds": 0.1}


# ---------------------------------------------------------------- stage separation and safety

def test_stages_require_predecessors(tmp_path):
    store = Store(tmp_path / "store")
    with pytest.raises(CuratorError):
        validate(store, "v1", log=QUIET)
    with pytest.raises(CuratorError):
        publish(store, "v1", tmp_path / "out")


def test_publish_never_overwrites_and_stays_out_of_stage_dirs(tmp_path):
    src = tmp_path / "archive"
    write(src / "r.json", record())
    store, *_ = run_all(tmp_path, [src])
    publish(store, "v1", tmp_path / "out")
    with pytest.raises(CuratorError):
        publish(store, "v1", tmp_path / "out")
    with pytest.raises(CuratorError):
        publish(store, "v1", store.raw / "pub")


def test_ingested_code_is_never_executed(tmp_path):
    sentinel = tmp_path / "SENTINEL_CREATED"
    code = f"__import__('pathlib').Path({str(sentinel)!r}).touch()"
    src = tmp_path / "archive"
    write(src / "r.json", record(actual=code, expected=code, task={"id": "T1", "description": code}))
    (src / "evil.py").write_text(code + "\n", encoding="utf-8")
    store, _, records, _ = run_all(tmp_path, [src])
    publish(store, "v1", tmp_path / "out")
    assert not sentinel.exists()
    assert records[0]["actual"] == code  # preserved as inert data
    assert all(not e["source_path"].endswith(".py") for e in read_jsonl(store.manifest))


def test_curator_source_has_no_execution_primitives():
    banned = [r"(?<![\w.])eval\(", r"(?<![\w.])exec\(", r"\bsubprocess\b", r"\bos\.system\b",
              r"\bos\.popen\b", r"\bimportlib\b", r"__import__", r"\bpickle\b", r"\bmarshal\b",
              r"\brunpy\b", r"(?<![\w.])compile\(", r"shell\s*=\s*True", r"\bos\.exec", r"\bos\.spawn"]
    for path in CURATOR_SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for pattern in banned:
            assert not re.search(pattern, text), f"{path.name} matches {pattern}"


# ---------------------------------------------------------------- metrics

def _r(task, model, actual, expected="A", flags=()):
    return {"task": {"id": task}, "model_key": model, "actual": actual, "expected": expected,
            "exact_match": None if actual is None or expected is None else actual == expected,
            "receipt_passed": None, "evidence_complete": not flags, "evidence_flags": list(flags)}


def test_consistently_wrong_is_reliable_but_incorrect():
    g = group_metrics([_r("T", "m", "B") for _ in range(4)])
    assert g["correctness"]["value"] == 0.0
    assert g["reliability"]["pairwise_agreement"]["value"] == 1.0
    assert g["reliability"]["modal_agreement"]["value"] == 1.0
    assert g["consistently_wrong"] is True


def test_correct_but_unreliable_metrics_are_separate():
    g = group_metrics([_r("T", "m", x) for x in ["A", "A", "B", "C"]])
    assert g["correctness"]["exact"] == "1/2"
    assert g["reliability"]["pairwise_agreement"]["exact"] == "1/6"  # C(2,2)/C(4,2)
    assert g["reliability"]["modal_agreement"]["exact"] == "1/2"
    assert g["reliability"]["distinct_outputs"] == 3


def test_reliability_needs_two_outputs_and_unscored_runs_excluded():
    g = group_metrics([_r("T", "m", "A"), _r("T", "m", None)])
    assert g["reliability"]["pairwise_agreement"] is None and g["reliability"]["note"]
    assert g["correctness"]["exact"] == "1/1" and g["unscored_runs"] == 1
    g2 = group_metrics([_r("T", "m", "A", expected=None), _r("T", "m", "A", expected=None)])
    assert g2["correctness"] is None and g2["reliability"]["pairwise_agreement"]["value"] == 1.0


def test_metrics_grouped_by_task_and_model():
    m = compute([_r("T1", "a", "A"), _r("T1", "a", "A"), _r("T1", "b", "A"), _r("T2", "a", "B")])
    keys = [(g["task_id"], g["model_key"]) for g in m["per_group"]]
    assert keys == [("T1", "a"), ("T1", "b"), ("T2", "a")]
    assert m["overall"]["correctness_micro"]["exact"] == "3/4"


def test_pairwise_agreement_matches_repository_reliability_tool():
    spec = importlib.util.spec_from_file_location("emr", REPO / "tools" / "exact_match_reliability.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)  # repository's own trusted tool, not ingested data
    for seq in ["AABB", "AAAA", "ABCA", "AB", "AAABBC"]:
        ours = group_metrics([_r("T", "m", x) for x in seq])["reliability"]["pairwise_agreement"]
        theirs = tool.summarize([{"answer": x, "correct": x == "A"} for x in seq])
        assert Fraction(ours["exact"]) == Fraction(theirs["agreement_exact"])


# ---------------------------------------------------------------- end to end on shipped examples

def test_examples_end_to_end_and_originals_unchanged(tmp_path):
    examples = tmp_path / "examples"
    shutil.copytree(EXAMPLES, examples)
    before = tree_fingerprint(examples)
    store_dir, out = tmp_path / "store", tmp_path / "published"
    sources = ["--source", str(examples / "eval_archive"), "--source", str(examples / "repo_export")]
    assert curate(["--json", "collect", "--store", str(store_dir), *sources]) == 0
    assert curate(["--json", "validate", "--store", str(store_dir), "--dataset-version", "2026.12.05",
                   "--authorizations", str(examples / "authorizations.json")]) == 0
    assert curate(["--json", "publish", "--store", str(store_dir), "--dataset-version", "2026.12.05",
                   "--out", str(out)]) == 0
    assert tree_fingerprint(examples) == before, "source records must be preserved unchanged"

    summary = json.loads((store_dir / "validated" / "2026.12.05" / "summary.json").read_text())
    assert summary["collection_entries"] == 17 and summary["records_read"] == 21
    assert summary["accepted_unique"] == 16 and summary["duplicates_removed"] == 2
    assert summary["excluded_security_screen"] == 1 and summary["records_flagged"] == 4
    assert summary["skipped_by_reason"] == {"json_error": 1, "not_authorized": 1, "not_completed": 1}

    rows = list(csv.DictReader((out / "dataset.csv").open(encoding="utf-8")))
    assert len(rows) == 16 == len((out / "dataset.jsonl").read_text().splitlines())
    metrics = json.loads((out / "metrics.json").read_text())
    assert metrics["overall"]["correctness_micro"]["exact"] == "3/5"
    assert metrics["overall"]["mean_pairwise_agreement_over_groups"]["exact"] == "7/12"
    assert metrics["overall"]["consistently_wrong_groups"] == ["SYN-DATEPARSE-002 / synthetic-model-alpha@1.0"]
    report = (out / "EVIDENCE_REPORT.md").read_text()
    assert "Metric definitions" in report and "pairwise agreement" in report
    for f in out.iterdir():
        assert "CVE-0000" not in f.read_text(encoding="utf-8")
    pub = json.loads((out / "publication.json").read_text())
    for name, meta in pub["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == meta["sha256"]
    # raw store still matches its content addresses
    for e in read_jsonl(store_dir / "collection" / "manifest.jsonl"):
        assert hashlib.sha256((store_dir / e["raw_path"]).read_bytes()).hexdigest() == e["raw_sha256"]
