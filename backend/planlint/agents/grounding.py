"""Grounding checks for agent output — the deterministic gate every agent's output
validator runs before anything an agent wrote reaches a reviewer.

Three rules, each a way an agent could mislead while sounding right:
- a citation must name a node the agent actually opened (`unseen`);
- a verdict word ("complies", "does not meet", "held for review") must match a
  verdict the checker reached — or one the checker itself discussed, as a
  cross-source review does ("schedule 36 in (complies) vs label 30 in (violates)")
  (`verdict_claims`, `allowed_claims`);
- a magnitude with a unit must equal one printed in something the agent opened, in
  any notation (2'-6" is 30 in; 815 mm is 32 in) (`ungrounded_numbers`).
Bare numbers — clause ids, tags, counts — are never treated as magnitudes.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from planlint.models import VerdictType

_MM_PER_IN = 25.4
_IN_PER_M = 39.3701
_M2_PER_FT2 = 0.092903

# Branches in priority order at each position. A number glued to a letter, a dot or
# a slash (D4, 404.2.3, the 4 of 1/4") never starts a magnitude — except after an
# "x", the way sizes are printed (3'-0"x7'-0").
_START = r"(?<![A-WYZa-wyz0-9_./])"
_NUM = r"\d+(?:\.\d+)?"
_INCH_WORD = (
    r"in(?=\s*[(\[).,;:]|\s*$|\s+(?:wide|clear|min\w*|max\w*|high|deep|tall|long|of|vs|and|or|to|x|by|from)\b)"
)
_QUANTITY = re.compile(
    rf"{_START}(?P<ft>\d+)\s*['′]\s*-?\s*(?:(?P<fin>{_NUM})(?:\s+(?P<fnum>\d+)/(?P<fden>\d+))?\s*[\"″]?)?"
    rf"|{_START}(?P<am>{_NUM})\s*(?:m²|m2\b|sq\.?\s*m\b|square\s+met(?:re|er)s?)"
    rf"|{_START}(?P<af>{_NUM})\s*(?:ft²|ft2\b|sq\.?\s*ft\b|sf\b|square\s+f(?:ee|oo)t)"
    rf"|{_START}(?P<mm>{_NUM})\s*mm\b"
    rf"|{_START}(?P<m>{_NUM})\s*m\b(?![²2])"
    rf"|{_START}(?P<inch>{_NUM})(?:\s+(?P<inum>\d+)/(?P<iden>\d+))?\s*(?:[\"″]|inch(?:es)?\b|{_INCH_WORD})"
    rf"|{_START}1\s*:\s*(?P<ratio>{_NUM})"
    rf"|{_START}(?P<pct>{_NUM})\s*%",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Quantity:
    """A magnitude read from text: lengths in inches, areas in m², slopes as a
    grade fraction (rise/run)."""

    kind: Literal["length", "area", "slope"]
    value: float
    text: str


def _fraction(numerator: str | None, denominator: str | None) -> float:
    if numerator and denominator and float(denominator) != 0:
        return float(numerator) / float(denominator)
    return 0.0


def quantities(text: str) -> list[Quantity]:
    """Every unit-bearing magnitude in `text`, in order of appearance."""
    out: list[Quantity] = []
    for match in _QUANTITY.finditer(text):
        g = match.groupdict()
        raw = match.group(0).strip()
        if g["ft"] is not None:
            inches = float(g["fin"] or 0) + _fraction(g["fnum"], g["fden"])
            out.append(Quantity("length", float(g["ft"]) * 12 + inches, raw))
        elif g["am"] is not None:
            out.append(Quantity("area", float(g["am"]), raw))
        elif g["af"] is not None:
            out.append(Quantity("area", float(g["af"]) * _M2_PER_FT2, raw))
        elif g["mm"] is not None:
            out.append(Quantity("length", float(g["mm"]) / _MM_PER_IN, raw))
        elif g["m"] is not None:
            out.append(Quantity("length", float(g["m"]) * _IN_PER_M, raw))
        elif g["inch"] is not None:
            out.append(Quantity("length", float(g["inch"]) + _fraction(g["inum"], g["iden"]), raw))
        elif g["ratio"] is not None and float(g["ratio"]) > 0:
            out.append(Quantity("slope", 1.0 / float(g["ratio"]), raw))
        elif g["pct"] is not None:
            out.append(Quantity("slope", float(g["pct"]) / 100.0, raw))
    return out


def _close(kind: str, a: float, b: float) -> bool:
    if kind == "slope":
        return abs(a - b) <= 0.002
    floor = 0.6 if kind == "length" else 0.05
    return abs(a - b) <= max(floor, 0.02 * max(abs(a), abs(b)))


def ungrounded_numbers(text: str, corpus: Iterable[str]) -> list[str]:
    """The magnitudes in `text` that match nothing in `corpus` (everything the agent
    opened), compared by kind with a unit-aware tolerance."""
    known: list[Quantity] = [q for source in corpus for q in quantities(source)]
    return [
        q.text
        for q in quantities(text)
        if not any(k.kind == q.kind and _close(q.kind, q.value, k.value) for k in known)
    ]


def unseen(cites: Iterable[str], seen: Collection[str]) -> list[str]:
    """Cited ids the agent never opened, each once, in citation order."""
    out: list[str] = []
    for cite in cites:
        if cite not in seen and cite not in out:
            out.append(cite)
    return out


# Negated and failing phrasing first: its spans are removed before the positive
# words are read, so "does not comply" never also counts as "comply".
_FAILS = re.compile(
    r"\b(?:violat\w*|fail(?:s|ed|ing)?|non-?complian\w*|not\s+complian\w*"
    r"|(?:does|do|did)\s*(?:not|n't)\s+(?:comply|meet|pass|satisfy)"
    r"|below\s+the\s+minimum|above\s+the\s+maximum|exceeds\s+the\s+maximum"
    r"|too\s+(?:narrow|steep|small|short|low))\b",
    re.IGNORECASE,
)
_REVIEW = re.compile(
    r"\b(?:needs?\s+(?:a\s+)?(?:human\s+)?review|held\s+for\s+review|sent\s+(?:it\s+)?(?:to|for)\s+review"
    r"|(?:set|left)\s+for\s+review|cannot\s+be\s+(?:auto-?)?verdicted|not\s+machine-?checkable)\b",
    re.IGNORECASE,
)
_PASSES = re.compile(r"\b(?:compl(?:ies|y|iant)|passe[sd]|meets|satisf(?:ies|y))\b", re.IGNORECASE)


def verdict_claims(text: str) -> set[VerdictType]:
    """The verdicts `text` asserts, read the way a reviewer would."""
    claims: set[VerdictType] = set()
    if _FAILS.search(text):
        claims.add(VerdictType.VIOLATES)
        text = _FAILS.sub(" ", text)
    if _REVIEW.search(text):
        claims.add(VerdictType.NEEDS_REVIEW)
        text = _REVIEW.sub(" ", text)
    if _PASSES.search(text):
        claims.add(VerdictType.COMPLIES_WITH)
    return claims


def allowed_claims(verdicts: Iterable[Mapping]) -> set[VerdictType]:
    """What agent text about an asset may assert: the verdicts the checker reached,
    plus any it discussed in its own reasons (a cross-source review names both
    sides' outcomes)."""
    allowed: set[VerdictType] = set()
    for verdict in verdicts:
        allowed.add(VerdictType(verdict["verdict"]))
        allowed |= verdict_claims(verdict.get("reason") or "")
    return allowed
