# Exact-match reliability receipt

An optional offline statistics utility for recorded benign synthetic task answers. It does not execute models, agents, code from inputs, or network requests; it does not authorize or qualify any system. Keep one fixed task per input file. The caller supplies correctness labels from a separate trusted verifier.

## Usage

Create a JSONL file, one observation per line, in acquisition order:

```json
{"answer":"4","correct":true}
{"answer":"5","correct":false}
{"answer":"4","correct":true}
{"answer":"4","correct":true}
```

Run:

```bash
python tools/exact_match_reliability.py answers.jsonl
python tools/exact_match_reliability.py answers.jsonl --iid
python tools/exact_match_reliability.py --self-test
```

Use --iid only when the recorded outputs are independently and identically sampled for the same task, without outcome-based sorting, stopping, selection or grouping. Without it the utility reports descriptive statistics only. Output strings are compared literally, including whitespace. Caller-defined canonicalization must be fixed before data collection. No answer strings are emitted in the receipt.

## Mathematics

For r observations and exact-answer histogram counts c_i, let Q=choose(r,2), P=sum choose(c_i,2), T=sum choose(c_i,3). Agreement U=P/Q. For r>=4 under iid sampling, H3=T/choose(r,3) and H4=(choose(P,2)-3T)/(3 choose(r,4)). The latter counts disjoint successful pairs of edges. An unbiased variance estimator is

    Vhat = (U-H4 + 2(r-2)(H3-H4))/Q.

It may be negative in individual small samples (AABB gives -2/9). Do not clip it and call it unbiased, or use it as a normal confidence interval. The reported general lower confidence bound instead uses Hoeffding on disjoint consecutive pairs and is conservative under iid sampling; the exact all-success binomial lower endpoint .05^(1/m) is separately reported only when every one of m disjoint pairs agrees. This is not a claim of perfect reliability. No bounds are computed without the caller's iid declaration.

Correctness is the observed fraction of separately verified labels, not inferred from agreement. There is no automatic PASS decision. Costs of reading strings and canonicalization are additional to expected O(r) histogram bookkeeping, with O(distinct answers) storage and no pair matrix. Exact integer/rational arithmetic has its own bit-complexity costs. Model calls are not reduced.

## Validation

The standalone self-test passed 9,837 exhaustive ternary sequences of lengths 2–8, checking agreement and the variance formula against explicit edge enumeration, plus negative-variance, small-sample and consistently-wrong controls. A CLI smoke confirmed 100% agreement with 0% correctness. No model inference or full repository test suite was run for this optional tool.

The derivation is an application of classical U-statistic mathematics to the [AI-Agent-Reliability-Statistical-Correction](https://github.com/jacksonjp0311-gif/AI-Agent-Reliability-Statistical-Correction). It is not a new general theorem.
