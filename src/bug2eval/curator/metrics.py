"""Correctness and exact-match reliability, computed and reported separately.

Definitions (per group = same task id + same model key, over deduplicated,
accepted records):

* correctness = correct / scored, where a run is *scored* when both a recorded
  expected and a recorded actual result exist, and *correct* when the two are
  exactly equal as strings (non-string values compared as canonical JSON).
  Correctness answers "did the output match the reference?".

* exact-match reliability looks only at recorded actual outputs, never at the
  expected result. For r >= 2 runs with an actual output and histogram counts
  c_i of identical outputs:
    - pairwise_agreement = sum_i C(c_i, 2) / C(r, 2)  (probability that two
      distinct runs drawn without replacement produced byte-identical output;
      same statistic as tools/exact_match_reliability.py "agreement")
    - modal_agreement   = max_i c_i / r  (share of runs equal to the most
      common output)
  Reliability answers "does the system give the same answer when re-run?".
  A model can be perfectly reliable and always wrong; the two numbers are
  never combined. Groups with fewer than two runs report reliability as null.
  These are descriptive statistics; no iid assumption or confidence bound is
  made here (use tools/exact_match_reliability.py --iid for that).
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from fractions import Fraction
from math import comb


def _ratio(num: int, den: int) -> dict | None:
    if den == 0:
        return None
    f = Fraction(num, den)
    return {"value": round(float(f), 6), "exact": f"{f.numerator}/{f.denominator}", "num": num, "den": den}


def group_metrics(records: list[dict]) -> dict:
    scored = [r for r in records if r.get("exact_match") is not None]
    correct = sum(1 for r in scored if r["exact_match"])
    outputs = [r["actual"] for r in records if r.get("actual") is not None]
    counts = Counter(outputs)
    n = len(outputs)
    if n >= 2:
        agreeing = sum(comb(c, 2) for c in counts.values())
        pairwise = _ratio(agreeing, comb(n, 2))
        modal = _ratio(max(counts.values()), n)
    else:
        pairwise = modal = None
    receipts = [r["receipt_passed"] for r in records if r.get("receipt_passed") is not None]
    out = {
        "runs": len(records),
        "correctness": _ratio(correct, len(scored)),
        "unscored_runs": len(records) - len(scored),
        "reliability": {
            "runs_with_output": n,
            "distinct_outputs": len(counts),
            "pairwise_agreement": pairwise,
            "modal_agreement": modal,
            "note": None if n >= 2 else "insufficient repeats (need >= 2 runs with an actual output)",
        },
        "receipt_pass_rate": _ratio(sum(receipts), len(receipts)),
        "runs_with_flags": sum(1 for r in records if not r.get("evidence_complete", True)),
    }
    c, p = out["correctness"], pairwise
    out["consistently_wrong"] = bool(c and p and c["num"] == 0 and p["num"] == p["den"])
    return out


def compute(records: list[dict]) -> dict:
    groups: "OrderedDict[tuple, list]" = OrderedDict()
    for r in sorted(records, key=lambda r: (str(r["task"].get("id")), r["model_key"])):
        groups.setdefault((str(r["task"].get("id")), r["model_key"]), []).append(r)
    per_group = []
    for (task, model), rs in groups.items():
        per_group.append({"task_id": task, "model_key": model, **group_metrics(rs)})
    scored = [r for r in records if r.get("exact_match") is not None]
    rel = [g["reliability"]["pairwise_agreement"] for g in per_group if g["reliability"]["pairwise_agreement"]]
    mean_pairwise = sum(Fraction(x["exact"]) for x in rel) / len(rel) if rel else None
    by_model: "OrderedDict[str, list]" = OrderedDict()
    for r in sorted(records, key=lambda r: r["model_key"]):
        by_model.setdefault(r["model_key"], []).append(r)
    return {
        "schema": "bug2eval-curator-metrics/1",
        "definitions": __doc__.strip(),
        "overall": {
            "runs": len(records),
            "correctness_micro": _ratio(sum(1 for r in scored if r["exact_match"]), len(scored)),
            "groups": len(per_group),
            "groups_with_reliability": len(rel),
            "mean_pairwise_agreement_over_groups": None if mean_pairwise is None else {
                "value": round(float(mean_pairwise), 6), "exact": f"{mean_pairwise.numerator}/{mean_pairwise.denominator}"},
            "consistently_wrong_groups": [f'{g["task_id"]} / {g["model_key"]}' for g in per_group if g["consistently_wrong"]],
        },
        "per_model": [{"model_key": m, "runs": len(rs),
                       "correctness_micro": _ratio(sum(1 for r in rs if r.get("exact_match")),
                                                   sum(1 for r in rs if r.get("exact_match") is not None))}
                      for m, rs in by_model.items()],
        "per_group": per_group,
    }
