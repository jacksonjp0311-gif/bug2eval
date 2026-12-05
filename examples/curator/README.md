# Curator examples (synthetic, benign)

Every record here is synthetic. Tasks are ordinary functional bugs: off-by-one pagination,
ISO date parsing, half-up rounding and slug hyphen collapse. Models are fictional
(`synthetic-model-alpha`, `synthetic-model-beta`).

| File | Exercises |
|---|---|
| `eval_archive/offbyone_alpha_run1.json` + `offbyone_alpha_runs2-4.jsonl` | 4 identical correct runs: correctness 100%, reliability 100% |
| `eval_archive/offbyone_beta_runs.jsonl` | 3 runs, 2 distinct outputs: correctness 2/3, pairwise agreement 1/3 |
| `eval_archive/date_parse_alpha/run-*.json` | 3 identical wrong runs: reliability 100%, correctness 0% (consistently wrong) |
| `eval_archive/rounding_beta.json` | JSON list of 2 disagreeing runs |
| `eval_archive/rounding_alpha_missing_receipt_runtime.json` | `missing_test_receipt`, `missing_runtime` |
| `eval_archive/slug_alpha_missing_expected.json` | `missing_expected_result` (unscored for correctness) |
| `eval_archive/slug_missing_model.json` | `missing_model_metadata` |
| `eval_archive/slug_beta_unauthorized.json` | skipped: `not_authorized` |
| `eval_archive/slug_beta_incomplete.json` | skipped: `not_completed` |
| `eval_archive/malformed_truncated.json` | skipped: `json_error` |
| `eval_archive/excluded_security_placeholder.json` | excluded by the content screen; placeholder text only, no exploit content |
| `repo_export/evals/offbyone_alpha_run1.json` | byte-identical duplicate |
| `repo_export/evals/offbyone_alpha_run1_reformatted.json` | same content, different bytes: content-hash duplicate |
| `repo_export/receipts/SYN-RECEIPT-005-run.json` | `bug2eval run` receipt format, authorized by hash in `authorizations.json` |

See [docs/CURATOR.md](../../docs/CURATOR.md) for commands and expected counts.
