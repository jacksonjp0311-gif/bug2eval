# Bug2Eval data curator

`bug2eval-curate` turns **authorized, completed functional regression records** from your
repositories and local evaluation archives into a versioned, deduplicated dataset with an
evidence report. It is a separate tool from `bug2eval capture/validate/run`: it never runs
verifiers, agents, or any ingested code. It only reads records that already exist.

```text
sources (read-only) ──collect──▶ raw/ (immutable originals) ──validate──▶ validated/<version>/ ──publish──▶ JSONL · CSV · metrics · report
```

## Three separate stages

Each stage is its own command and reads only the previous stage's output.

| Stage | Reads | Writes | Does |
|---|---|---|---|
| `collect` | source directories | `store/raw/`, `store/collection/manifest.jsonl` | Copies every `*.json`/`*.jsonl` byte-for-byte into a content-addressed, read-only raw store (`raw/<sha[:2]>/<sha256>.<ext>`) and appends provenance: source path, relative path, mtime, collection time, and Git HEAD commit/branch/remote (read from `.git` metadata, no `git` process). No parsing. |
| `validate` | raw store + manifest | `store/validated/<version>/{records,ledger}.jsonl`, `summary.json` | Parses JSON as data, applies gates and the content screen, normalizes to `bug2eval-curated-record/1.0`, flags missing evidence, dedupes by content hash. A version is written once and never overwritten. |
| `publish` | one validated version | `out/{dataset.jsonl,dataset.csv,metrics.json,EVIDENCE_REPORT.md,publication.json}` | Computes metrics and exports. Refuses a non-empty output directory and refuses to write inside `raw/`, `collection/` or `validated/`. |

```bash
bug2eval-curate collect  --store curation --source ~/eval-archives --source ~/src/my-repo
bug2eval-curate validate --store curation --dataset-version 2026.12.05 [--authorizations auth.json]
bug2eval-curate publish  --store curation --dataset-version 2026.12.05 --out published/2026.12.05
```

`python -m bug2eval.curator ...` works too. Add `--json` before the subcommand for quiet
machine-readable output. Exit code `2` means a stage-order or integrity error.

## Safety boundaries

- **Data only.** Records are read with `json.loads`. The curator contains no `eval`, `exec`,
  `subprocess`, dynamic import or deserialization of executable formats (a test enforces this).
  Only `.json`/`.jsonl` files are collected; source code files are ignored.
- **Read-only sources.** Sources are opened for reading only; the store may not overlap a source.
  Tests fingerprint the source tree (sha256 + mtime) before and after a full run.
- **Preserved originals.** Raw objects are content-addressed, chmod read-only, and re-verified
  against their sha256 every time `validate` reads them.
- **Benign scope.** A conservative content screen excludes records that look like vulnerability
  reproduction or exploit material (category such as `security`/`exploit`/`cve`, or terms such as
  CVE/CWE identifiers, exploit, payload, shellcode, RCE, SQL/command/code injection, XSS/SSRF,
  buffer overflow, use-after-free, privilege escalation, PoC). Excluded records are logged in the
  ledger by raw hash and rule name only, never normalized, and never published. A false positive
  costs one benign record; reword it and collect again.

## Gates

A record is accepted only when it is both:

- **authorized** – `"authorized": true`, `"authorization": {"authorized": true, ...}`, or its raw
  sha256 is listed in an `--authorizations` file (`{"authorized_raw_sha256": [...]}`), which lets an
  owner authorize existing records without editing them; and
- **completed** – `"status"` is `completed`/`complete`/`done`/`finished`; for Bug2Eval run receipts,
  `after_verify` has an exit code and neither the verifier nor the agent timed out.

Everything else is skipped with a logged reason (`not_authorized`, `not_completed`, `json_error`,
`not_a_json_object`, `not_utf8`).

## Input formats

**Regression record** (`bug2eval-regression-record/1`), one object per `.json`, a list, an object
with `records: [...]`, or one object per `.jsonl` line:

```json
{
  "record_type": "bug2eval-regression-record/1",
  "record_id": "SYN-OFFBYONE-001-alpha-1",
  "authorized": true,
  "status": "completed",
  "task": {"id": "SYN-OFFBYONE-001", "description": "paginate() drops the last item", "category": "functional"},
  "run": {"run_id": "SYN-OFFBYONE-001-alpha-run1", "attempt": 1, "recorded_at": "2026-12-01T11:00:00Z"},
  "expected": "[7, 8, 9]",
  "actual": "[7, 8, 9]",
  "test_receipt": {"command": ["python", "-m", "pytest", "-q"], "exit_code": 0, "passed": true},
  "model": {"name": "synthetic-model-alpha", "version": "1.0", "provider": "synthetic"},
  "runtime": {"seconds": 2.1, "platform": "linux"},
  "provenance": {"repository": "https://github.com/example/synthetic", "commit": "abc123"}
}
```

Aliases accepted: `expected_result`/`expected_output`, `actual_result`/`actual_output`, a nested
`result` object, top-level `task_id`/`task_description`/`run_id`.

**Bug2Eval run receipt** (the JSON written by `bug2eval run`): task = `case_id`/`title`,
expected = `"pass"`, actual = `"pass"`/`"fail"` from `passed`, receipt = verifier results and
integrity, runtime = verifier duration. Receipts carry no model or provenance, so they are flagged
unless those keys are added by the archive that stored them.

## Normalized record (`bug2eval-curated-record/1.0`)

`schema`, `schema_version`, `dataset_version`, `record_id` (`b2e-` + first 16 hex of the content
hash), `content_hash`, `source_format`, `source_record_id`, `task`, `run`, `model_key`
(`name@version`), `expected`, `actual`, `exact_match`, `receipt_passed`, `test_receipt`, `model`,
`runtime`, `provenance.recorded` (from the record), `provenance.collection` (every source location
and Git commit it was collected from), `duplicate_count`, `evidence_flags`, `evidence_complete`.

Non-string expected/actual values are stored as canonical JSON strings (sorted keys, no spaces) so
comparison is exact and reproducible.

## Deduplication

`content_hash` = sha256 of the canonical JSON of the normalized content: task, run, expected,
actual, test receipt, model, runtime and recorded provenance. Collection location, collection time
and dataset version are excluded, so a byte-identical copy in another directory and a reformatted
copy (different whitespace or key order) both collapse into one record whose
`provenance.collection` lists every location. Distinct runs stay distinct because the run identity
(`run_id`, `attempt`, `recorded_at`) is part of the hash; records without a run id are flagged
`missing_run_id` because identical repeats without one cannot be told apart from copies.

## Missing-evidence flags

`missing_task_description`, `missing_expected_result`, `missing_actual_result`,
`missing_test_receipt`, `missing_model_metadata` (no model name), `missing_runtime`,
`missing_provenance` (recorded provenance has no repository/source/archive/origin),
`missing_run_id`. Any of these sets `evidence_complete: false`. Flagged records remain in the
dataset so gaps are visible; filter on `evidence_complete` for a strict subset.
`receipt_disagrees_with_exact_match` is a consistency warning (the recorded test receipt says pass
but expected ≠ actual, or vice versa) and does not mark evidence incomplete.

## Metrics: correctness vs exact-match reliability

Both are computed per group = same `task.id` + same `model_key`, over deduplicated accepted
records, and are never combined into one score.

- **Correctness** = correct ÷ scored. A run is *scored* when both a recorded expected and a recorded
  actual result exist; it is *correct* when they are exactly equal as strings. Runs without both are
  reported as unscored, never guessed. Overall correctness is the micro-average over scored runs.
- **Exact-match reliability** ignores the expected result entirely. For the r ≥ 2 runs that have an
  actual output, with c_i runs per distinct output string:
  - *pairwise agreement* = Σ C(c_i, 2) ÷ C(r, 2): the share of unordered pairs of distinct runs whose
    outputs are byte-identical. This is the same statistic as `agreement` in
    [`tools/exact_match_reliability.py`](EXACT_MATCH_RELIABILITY.md), and a test checks they agree.
  - *modal agreement* = max c_i ÷ r: the share of runs equal to the most common output.
  - Groups with fewer than two outputs report reliability as `null`.
- A group with reliability 1 and correctness 0 is reported as **consistently wrong**.
- Values are reported as both decimals and exact fractions. They are descriptive: no iid
  assumption, variance or confidence bound is claimed. Use `tools/exact_match_reliability.py --iid`
  on a single task's ordered runs if you need those.

## Example

`examples/curator/` contains synthetic, benign records only (off-by-one pagination, ISO date
parsing, half-up rounding, slug hyphen collapse, and a synthetic Bug2Eval run receipt), including a
byte-identical duplicate, a reformatted duplicate, missing-evidence records, an unauthorized record,
an incomplete record, a malformed file, repeated runs, and one placeholder record labelled as
security material that contains no exploit content and exists only to prove it is excluded.

```bash
bug2eval-curate collect  --store /tmp/b2e/store --source examples/curator/eval_archive --source examples/curator/repo_export
bug2eval-curate validate --store /tmp/b2e/store --dataset-version 2026.12.05 --authorizations examples/curator/authorizations.json
bug2eval-curate publish  --store /tmp/b2e/store --dataset-version 2026.12.05 --out /tmp/b2e/published
```

Expected: 17 files collected (16 unique raw objects), 21 records read, 3 skipped (1 malformed,
1 unauthorized, 1 incomplete), 1 excluded by the screen, 2 duplicates removed, 16 accepted, 4 with
missing-evidence flags; correctness 9/15 = 60%, mean pairwise agreement over the 4 groups with
repeats 7/12 ≈ 58.3%, and `SYN-DATEPARSE-002 / synthetic-model-alpha@1.0` consistently wrong.
