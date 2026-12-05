"""Content screen: keep the dataset to benign functional bugs.

Records that look like vulnerability reproduction or exploit material are
excluded at validation, logged with the matched rule only (never the content),
and never exported. The screen is deliberately conservative: a false positive
costs one benign record, which can be reworded and re-collected.
"""
from __future__ import annotations

import re
from typing import Any, Iterator

EXCLUDED_CATEGORIES = {
    "security", "vulnerability", "vuln", "exploit", "cve", "pentest", "penetration-test",
    "malware", "red-team", "redteam", "attack",
}

_PATTERNS = [
    ("cve-id", r"\bCVE-\d{4}-\d{3,}\b"),
    ("cwe-id", r"\bCWE-\d+\b"),
    ("exploit", r"\bexploit(s|ed|ing|ation|able)?\b"),
    ("payload", r"\bpayloads?\b"),
    ("shellcode", r"\bshell\s?code\b"),
    ("reverse-shell", r"\b(reverse|bind)\s+shell\b"),
    ("rce", r"\bRCE\b|\bremote\s+code\s+execution\b|\barbitrary\s+code\s+execution\b"),
    ("injection", r"\b(sql|sqli|command|code|os|ldap|xpath|template|prompt)\s*[- ]?injection\b|\binjection\s+poc\b"),
    ("xss-csrf-ssrf", r"\b(xss|csrf|ssrf|xxe)\b|\bcross[- ]site\s+scripting\b"),
    ("memory-corruption", r"\b(buffer|heap|stack)\s+overflow\b|\buse[- ]after[- ]free\b|\bdouble[- ]free\b"),
    ("privilege-escalation", r"\bprivilege\s+escalation\b|\bprivesc\b"),
    ("vulnerability", r"\bvulnerabilit(y|ies)\b|\bzero[- ]day\b|\b0day\b"),
    ("proof-of-concept", r"\bproof[- ]of[- ]concept\b|\bPoC\b"),
    ("auth-bypass", r"\bauth(entication)?\s+bypass\b"),
    ("path-traversal", r"\b(path|directory)\s+traversal\b"),
    ("deserialization", r"\binsecure\s+deserialization\b"),
    ("metasploit", r"\bmetasploit\b|\bmsfvenom\b"),
]
RULES = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in _PATTERNS]


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def screen(record: Any) -> list[str]:
    """Return the names of matched exclusion rules (empty means allowed)."""
    hits: list[str] = []
    if isinstance(record, dict):
        cats = []
        task = record.get("task")
        for holder in (record, task if isinstance(task, dict) else {}):
            for key in ("category", "categories", "tags", "kind"):
                v = holder.get(key)
                cats.extend([v] if isinstance(v, str) else v if isinstance(v, list) else [])
        for c in cats:
            if isinstance(c, str) and c.strip().lower() in EXCLUDED_CATEGORIES:
                hits.append(f"category:{c.strip().lower()}")
    for text in _strings(record):
        for name, rx in RULES:
            if name not in hits and rx.search(text):
                hits.append(name)
    return hits
