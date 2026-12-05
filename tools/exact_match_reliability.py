"""Offline exact-match statistics for recorded, benign synthetic answers.

No model execution, agent integration, network access, or automated qualification.
"""
from collections import Counter
from fractions import Fraction
from itertools import combinations, product
from math import comb, log, sqrt
import argparse
import json
from pathlib import Path


def summarize(records, *, iid=False):
    """One fixed task, preordered independent trials if iid=True.

    Each row: {"answer": str, "correct": bool}. Exact string equality only.
    Statistical confidence is deliberately separate from observed correctness.
    """
    counts = Counter()
    correct = matches = n = 0
    previous = None
    for record in records:
        if not isinstance(record, dict) or set(record) != {"answer", "correct"}:
            raise ValueError("Each row must contain exactly answer and correct")
        answer = record["answer"]
        if not isinstance(answer, str) or type(record["correct"]) is not bool:
            raise ValueError("answer must be a string and correct a boolean")
        counts[answer] += 1
        correct += record["correct"]
        if n % 2:
            matches += previous == answer
        previous = answer
        n += 1
    if n < 2:
        raise ValueError("At least two observations required")
    q = comb(n, 2)
    p = sum(comb(c, 2) for c in counts.values())
    t = sum(comb(c, 3) for c in counts.values())
    u = Fraction(p, q)
    variance = None
    if n >= 4 and iid:
        h3 = Fraction(t, comb(n, 3))
        h4 = Fraction(comb(p, 2) - 3*t, 3*comb(n, 4))
        variance = (u-h4+2*(n-2)*(h3-h4))/q
    m = n//2
    # Fixed conservative one-sided 95% Hoeffding bound for disjoint pairs.
    # When all agree, this bound is replaced by the exact all-success bound.
    lower = None
    method = None
    if iid:
        if matches == m:
            lower = .05**(1/m)
            method = "exact all-success binomial"
        else:
            lower = max(0., matches/m-sqrt(log(20)/(2*m)))
            method = "Hoeffding"
    # Switching bounds after seeing the outcome can lose nominal coverage.
    # The general reported bound is always Hoeffding; all-success exact
    # diagnostic is separately identified, not used in a combined gate.
    return {
        "schema": "exact-match-reliability/1",
        "observations": n, "distinct_answers": len(counts),
        "correct": correct, "observed_correctness": correct/n,
        "agreeing_pairs": p, "all_pairs": q,
        "agreement": float(u), "agreement_exact": str(u),
        "variance_unbiased_exact": str(variance) if variance is not None else None,
        "variance_may_be_negative": True,
        "disjoint_pairs": m, "disjoint_agreements": matches,
        "iid_assumed_by_caller": iid,
        "agreement_lower_95_hoeffding": max(0., matches/m-sqrt(log(20)/(2*m))) if iid else None,
        "all_success_exact_lower_95": lower if method == "exact all-success binomial" else None,
        "qualification": "NOT ASSESSED",
    }


def self_test():
    tested = 0
    for n in range(2, 9):
        for a in product("ABC", repeat=n):
            r = summarize(({"answer": x, "correct": x == "A"} for x in a), iid=True)
            edges = [(i,j) for i,j in combinations(range(n),2) if a[i]==a[j]]
            assert r["agreeing_pairs"] == len(edges)
            assert r["correct"] == a.count("A")
            if n >= 4:
                disjoint = sum(not(set(x)&set(y)) for x,y in combinations(edges,2))
                h4 = Fraction(disjoint,3*comb(n,4))
                h3 = Fraction(sum(a[i]==a[j]==a[k] for i,j,k in combinations(range(n),3)),comb(n,3))
                expected = (Fraction(len(edges),comb(n,2))-h4+2*(n-2)*(h3-h4))/comb(n,2)
                assert Fraction(r["variance_unbiased_exact"]) == expected
            tested += 1
    wrong = summarize([{"answer":"wrong","correct":False}]*4, iid=True)
    assert wrong["agreement"] == 1 and wrong["observed_correctness"] == 0
    assert summarize([{"answer":x,"correct":True} for x in "AABB"],iid=True)["variance_unbiased_exact"] == "-2/9"
    assert summarize([{"answer":"A","correct":True}]*2)["agreement_lower_95_hoeffding"] is None
    print(f"PASS: {tested} exhaustive categorical sequences and edge cases")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, help="JSONL of recorded answers")
    parser.add_argument("--iid", action="store_true", help="Declare preordered iid trials on one fixed task")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        if args.input is None:
            parser.error("provide input or --self-test")
        with args.input.open(encoding="utf-8") as f:
            result = summarize((json.loads(line) for line in f if line.strip()),iid=args.iid)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
