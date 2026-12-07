"""Deterministic checks for a prompt-as-code level. No model calls.

When is prose for the model. The compiler decides only the words always and
never, so a prose guard is never an error. A guard that is one or two edits
from always or never is a warning: the compiler would keep the rule.

Prescribes names the concepts whose invariants this rule is responsible for.
It does not make the rule the only writer: other rules may change that state
as long as they do not contradict the invariants.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .compile import static_guard_phrases

# Output-contract words and ordinary chess words that are not glossary concepts.
# Flagging them made the chess report unreadably noisy.
_ALLOW = {
    "Black",
    "East",
    "Ending",
    "False",
    "Delta",
    "Grid",
    "HTML",
    "Objects",
    "HasEnded",
    "HasLost",
    "HasWon",
    "JSON",
    "MessageToNewLevel",
    "NewLevel",
    "North",
    "Object",
    "Optional",
    "PersistencyKeys",
    "Player",
    "RandomData",
    "South",
    "Status",
    "True",
    "Updates",
    "View",
    "West",
    "White",
}

_CAMEL = re.compile(r"\b[A-Z][a-z0-9]*(?:[A-Z][A-Za-z0-9]*)+\b")
_CAP = re.compile(r"\b[A-Z][a-z]{3,}\b")
_CLOSED = re.compile(
    r"(?i)\b(?:values?|options?)\s*:\s*\w+(?:\s*,\s*\w+){2,}"
    r"|\bmust be one of\b"
    r"|\bonly one of\b"
    r"|\bexactly one of\b"
)
_SENTENCE_END = re.compile(r"(?:^|[.!?]['\"]?\s+|\n\s*)([A-Z][a-z]{3,})\b")
_BRACE = re.compile(r"\{[^{}]*\}")
_QUOTED = re.compile(r'"[^"]*"|\'[^\']*\'')

# Keys the compiler reads, plus Name, which every contract stores.
# Anything else is reported by exact spelling. No near-match.
_CONTRACT_KEYS = frozenset({"Name", "When", "when", "Prescribes", "prescribes"})
_CONCEPT_KEYS = frozenset({
    "definition",
    "definition_en",
    "role",
    "role_en",
    "invariants",
    "invariants_en",
    "scoped",
})


@dataclass(frozen=True)
class Finding:
    severity: str
    where: str
    message: str

    def __str__(self) -> str:
        place = self.where or "-"
        return f"{self.severity}: {place}: {self.message}"


def check_level(level: Mapping[str, Any]) -> list[Finding]:
    """Findings for one level dict. Errors first, then warnings, in source order."""
    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    glossary = _dict(level.get("Glossary", level.get("glossary")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    object_table = _dict(level.get("Objects", level.get("objects")))
    objects = set(object_table)
    concepts = set(glossary)
    rules = list(behaviors)
    rule_set = set(rules)
    known = concepts | rule_set | objects | _ALLOW
    findings: list[Finding] = []

    # Prescribes names the concepts whose invariants this rule is responsible for.
    # It does not make the rule the only writer: other rules may change that state
    # as long as they do not contradict the invariants. One concept still has one
    # responsible rule. Another rule may change that state.
    prescribed: dict[str, list[str]] = {}
    written = object_writers(level)
    for rule in rules:
        raw = behaviors.get(rule)
        text = raw if isinstance(raw, str) else ""
        contract = contracts.get(rule)
        when = ""
        if not isinstance(contract, dict):
            findings.append(Finding(
                "warning", rule,
                "No contract. The compiler treats the guard as always.",
            ))
        else:
            for name in _prescribes(contract):
                if name in concepts:
                    prescribed.setdefault(name, []).append(rule)
                elif name not in objects:
                    findings.append(Finding(
                        "error", rule,
                        f"Prescribes {name!r}, which is not a concept or an object.",
                    ))
            when = _when(contract)
            findings.extend(_when_findings(rule, when, known, concepts))
            findings.extend(_unknown_keys(rule, contract, _CONTRACT_KEYS, "contract"))
        findings.extend(_text_findings(rule, text, rules, known, concepts))

    for key in contracts:
        if key not in rule_set:
            findings.append(Finding(
                "error", str(key),
                "Contract for a rule that is not in Behaviors.",
            ))

    for name, entry in glossary.items():
        if isinstance(entry, dict):
            findings.extend(_unknown_keys(str(name), entry, _CONCEPT_KEYS, "concept"))
        if isinstance(entry, dict) and "shared" in entry:
            findings.append(Finding(
                "error", name,
                "The marker 'shared' is not allowed. Ownership has no exceptions.",
            ))
        owners = prescribed.get(name, [])
        if len(owners) > 1:
            joined = ", ".join(owners)
            findings.append(Finding(
                "error", name,
                f"Prescribed by more than one rule ({joined}).",
            ))
        mentioned = _mentioned(name, behaviors, contracts)
        # Prescribes counts as a mention. A concept with no owner is allowed
        # when some rule's When or Text names it.
        if not owners and not mentioned:
            findings.append(Finding(
                "warning", name,
                "Dead concept. No rule names it in When, Text, or Prescribes.",
            ))
        definition = ""
        if isinstance(entry, dict) and isinstance(entry.get("definition"), str):
            definition = entry["definition"]
        if definition and _CLOSED.search(definition):
            findings.append(Finding(
                "warning", name,
                "Definition looks like a closed list of values.",
            ))

    for name in object_table:
        owners = written.get(name, [])
        if len(owners) > 1:
            joined = ", ".join(owners)
            findings.append(Finding(
                "error", name,
                f"State prescribed by more than one rule ({joined}).",
            ))

    return _sorted(findings, rules, list(glossary), list(object_table))


def finding_records(level: Mapping[str, Any]) -> list[dict[str, str]]:
    """Checker notes as plain dicts for an API response. Never rejects a save."""
    return [
        {"severity": item.severity, "where": item.where, "message": item.message}
        for item in check_level(level)
    ]


def check_paths(paths: Sequence[str | Path]) -> dict[str, list[Finding]]:
    reports: dict[str, list[Finding]] = {}
    for raw in paths:
        path = Path(raw)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            reports[str(path)] = [Finding("error", "", f"Could not read level: {exc}")]
            continue
        if not isinstance(data, dict):
            reports[str(path)] = [Finding("error", "", "Level JSON must be an object.")]
            continue
        reports[str(path)] = check_level(data)
    return reports


def format_report(reports: Mapping[str, Sequence[Finding]]) -> str:
    chunks: list[str] = []
    for path, findings in reports.items():
        errors = sum(1 for item in findings if item.severity == "error")
        warnings = sum(1 for item in findings if item.severity == "warning")
        chunks.append(f"{path}: {errors} errors, {warnings} warnings")
        if not findings:
            chunks.append("  (no findings)")
        for item in findings:
            chunks.append(f"  {item}")
    return "\n".join(chunks) + ("\n" if chunks else "")


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    use_llm = "--llm" in args
    if use_llm:
        args = [arg for arg in args if arg != "--llm"]
    if not args or args[0] in {"-h", "--help"}:
        print(
            "usage: python -m core.prompt_as_code.check [--llm] <level.json> ...",
            file=sys.stderr,
        )
        return 2 if not args else 0
    reports = check_paths(args)
    sys.stdout.write(format_report(reports))
    failed = any(
        item.severity == "error" for findings in reports.values() for item in findings
    )
    if use_llm:
        failed = _run_llm(args) or failed
    return 1 if failed else 0


def _run_llm(paths: list[str]) -> bool:
    import asyncio

    from .llm_check import analyze_paths

    run = asyncio.run(analyze_paths(paths))
    print(
        f"llm: {len(run.findings)} findings, {run.calls} calls, {run.cached} cached, "
        f"tokens in={run.input_tokens} out={run.output_tokens}, model={run.model}"
    )
    for item in run.findings:
        print(f"llm: {item}")
    return any(item.severity == "error" for item in run.findings)


def _when_findings(rule: str, when: str, known: set[str], concepts: set[str]) -> list[Finding]:
    findings: list[Finding] = []
    near = _near_static(when)
    if near:
        findings.append(Finding(
            "warning", rule,
            f"When {when!r} is close to the static guard {near!r}. "
            "The compiler will not treat it as that guard.",
        ))
    findings.extend(_term_findings(rule, when, known, concepts, "When"))
    return findings


def _text_findings(
    rule: str, text: str, rules: list[str], known: set[str], concepts: set[str]
) -> list[Finding]:
    findings: list[Finding] = []
    for other in rules:
        if other == rule or not other:
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(other)}(?![A-Za-z0-9_])", text):
            findings.append(Finding(
                "warning", rule,
                f"Text mentions rule {other} by name.",
            ))
    findings.extend(_term_findings(rule, text, known, concepts, "Text"))
    return findings


def _term_findings(
    rule: str, text: str, known: set[str], concepts: set[str], part: str
) -> list[Finding]:
    findings: list[Finding] = []
    scanned = _blank_spans(text)
    sentence_starts = set(_SENTENCE_END.findall(text))
    seen: set[str] = set()
    for match in _CAMEL.finditer(scanned):
        token = match.group(0)
        if _skip_token(scanned, match.start(), token, known, seen):
            continue
        seen.add(token)
        findings.append(Finding(
            "warning", rule,
            f"{part} uses {token!r}, which is not a concept, object, or rule.",
        ))
    for match in _CAP.finditer(scanned):
        token = match.group(0)
        if token in sentence_starts or _skip_token(scanned, match.start(), token, known, seen):
            continue
        if any(ch.isupper() for ch in token[1:]):
            continue
        seen.add(token)
        findings.append(Finding(
            "warning", rule,
            f"{part} uses {token!r}, which is not a concept, object, or rule.",
        ))
    findings.extend(_alias_findings(rule, text, concepts, part))
    return findings


def _alias_findings(rule: str, text: str, concepts: set[str], part: str) -> list[Finding]:
    findings: list[Finding] = []
    lowered = text.lower()
    for name in sorted(concepts):
        if not _is_compound(name):
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text):
            continue
        spaced = _spaced(name)
        # Two-word splits ("active side") are ordinary English. Only longer
        # compounds are treated as a missed canonical name.
        if spaced and spaced.count(" ") >= 2 and spaced in lowered:
            findings.append(Finding(
                "warning", rule,
                f"{part} uses {spaced!r}, a spaced form of concept {name}.",
            ))
            continue
        typo = _typo_token(text, name)
        if typo:
            findings.append(Finding(
                "warning", rule,
                f"{part} uses {typo!r}, close to concept {name}.",
            ))
    return findings


def _near_static(quando: str) -> str | None:
    key = " ".join((quando or "").strip().lower().split())
    phrases = static_guard_phrases()
    if not key or key in phrases:
        return None
    best: str | None = None
    best_distance = 99
    for phrase in phrases:
        if abs(len(phrase) - len(key)) > 3:
            continue
        distance = _levenshtein(key, phrase)
        if distance < best_distance:
            best_distance = distance
            best = phrase
    if best is not None and 0 < best_distance <= 2:
        return best
    return None


def _mentioned(name: str, behaviors: Mapping[str, Any], contracts: Mapping[str, Any]) -> bool:
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
    for rule, text in behaviors.items():
        if isinstance(text, str) and pattern.search(text):
            return True
        contract = contracts.get(rule)
        if isinstance(contract, dict):
            when = _when(contract)
            if pattern.search(when):
                return True
    return False


def object_writers(level: Mapping[str, Any]) -> dict[str, list[str]]:
    """Object name to the rules that prescribe its state, in rule order.

    A rule prescribes an object's state when Prescribes names that object, or
    when the rule text writes it (`Set MatchStatus`, `Update ChessClock`).
    A mention, a read, or a noun such as "a MatchStatus update" is not a write.
    """
    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    names = list(_dict(level.get("Objects", level.get("objects"))))
    writers: dict[str, list[str]] = {}
    for rule, raw in behaviors.items():
        text = raw if isinstance(raw, str) else ""
        contract = contracts.get(rule)
        prescribed: list[str] = []
        when = ""
        if isinstance(contract, dict):
            prescribed = _prescribes(contract)
            when = _when(contract)
        for name in names:
            if name in prescribed or _writes_object(f"{when}\n{text}", name):
                writers.setdefault(name, []).append(str(rule))
    return writers


_WRITE_VERBS = "set|update|flip|increment|record|assign"


def _writes_object(text: str, name: str) -> bool:
    """True when a write verb takes this object as its target."""
    pattern = re.compile(
        rf"(?i)\b(?:{_WRITE_VERBS})\s+(?:the\s+|a\s+|an\s+|its\s+|that\s+)?{re.escape(name)}\b"
    )
    blank = _blank_spans(text)
    for match in pattern.finditer(blank):
        # Only a negation sitting on the verb ("do not set"), not an earlier "not".
        if re.search(r"(?i)(?:\bnever|\bnot|\bdon't|\bdo not)\s+$", blank[:match.start()]):
            continue
        return True
    return False


def _unknown_keys(
    where: str, entry: Mapping[str, Any], known_keys: frozenset[str], kind: str
) -> list[Finding]:
    return [
        Finding("warning", where, f"Unknown {kind} key {key!r}.")
        for key in entry
        if key not in known_keys
    ]


def _prescribes(contract: Mapping[str, Any]) -> list[str]:
    """Concept names this rule is responsible for.

    Prescribes names the concepts whose invariants this rule is responsible for.
    It does not make the rule the only writer: other rules may change that state
    as long as they do not contradict the invariants.
    """
    raw = contract.get("Prescribes", contract.get("prescribes", []))
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _when(contract: Mapping[str, Any]) -> str:
    raw = contract.get("When", contract.get("when", ""))
    return raw.strip() if isinstance(raw, str) else ""


def _blank_spans(text: str) -> str:
    """Hide quoted strings and {placeholders} without moving later indexes."""

    def spaces(match: re.Match[str]) -> str:
        return " " * len(match.group(0))

    return _QUOTED.sub(spaces, _BRACE.sub(spaces, text))


def _is_acronym(token: str) -> bool:
    return token.isupper() and len(token) <= 6


def _known_stem(token: str, known: set[str]) -> bool:
    """WhitePawn is the stem of the object WhitePawn1."""
    return any(
        name.startswith(token) and name[len(token):].isdigit()
        for name in known
    )


def _skip_token(text: str, start: int, token: str, known: set[str], seen: set[str]) -> bool:
    if token in known or token in seen or _is_acronym(token) or _known_stem(token, known):
        return True
    if start > 0 and text[start - 1] in ";-":
        return True
    if _follows_known(text, start, known) or _title_case(text, start):
        return True
    line_start = text.rfind("\n", 0, start) + 1
    return bool(re.match(r"\s*\d+\.", text[line_start:start]))


def _title_case(text: str, start: int) -> bool:
    """Skip the second word of a title, as in 'Sweet Dreams' or 'Grid Delta'."""
    prefix = text[:start].rstrip()
    word = re.search(r"([A-Za-z][A-Za-z0-9]*)$", prefix)
    return bool(word and word.group(1)[:1].isupper())


def _follows_known(text: str, start: int, known: set[str]) -> bool:
    """Skip a label glued to a known name, as in 'ChessClock Active side'."""
    prefix = text[:start].rstrip()
    if not prefix or not prefix[-1].isalnum():
        return False
    for name in known:
        if prefix.endswith(name):
            return True
    return False


def _is_compound(name: str) -> bool:
    return bool(re.search(r"[a-z][A-Z]", name))


def _spaced(name: str) -> str:
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+", name)
    return " ".join(part.lower() for part in parts if part)


def _typo_token(text: str, concept: str) -> str | None:
    if len(concept) < 6:
        return None
    target = concept.lower()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9]+", text):
        if token == concept or abs(len(token) - len(concept)) > 1:
            continue
        if _levenshtein(token.lower(), target) == 1:
            return token
    return None


def _levenshtein(left: str, right: str) -> int:
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    previous = list(range(len(right) + 1))
    for i, char in enumerate(left, 1):
        current = [i]
        for j, other in enumerate(right, 1):
            insert = current[j - 1] + 1
            delete = previous[j] + 1
            replace = previous[j - 1] + (char != other)
            current.append(min(insert, delete, replace))
        previous = current
    return previous[-1]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sorted(
    findings: Iterable[Finding],
    rules: list[str],
    concepts: list[str],
    objects: list[str] | None = None,
) -> list[Finding]:
    order = {name: index for index, name in enumerate(rules + concepts + (objects or []))}

    def key(item: Finding) -> tuple[int, int, str]:
        severity = 0 if item.severity == "error" else 1
        return (severity, order.get(item.where, 10_000), item.message)

    return sorted(findings, key=key)


if __name__ == "__main__":
    raise SystemExit(main())
