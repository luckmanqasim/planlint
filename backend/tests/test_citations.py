"""Code citations and sheet mentions read from drawing text — the deterministic half
of drawing → codebook and drawing → sheet linking. A citation is only a dotted (or
3–4 digit) section number that a code family or a SECTION/§ marker introduces, so a
bare number, a lumber callout, or an edition year never becomes a clause link."""

from __future__ import annotations

import pytest

from planlint.link.citations import parse_citations, parse_sheet_mentions


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("GRAB BARS PER ADA 604.5", ["604.5"]),
        ("SEE IBC SECTION 1010.1.1 AND § 404.2.3", ["1010.1.1", "404.2.3"]),
        ("ICC A117.1 SECTION 404.2.3", ["404.2.3"]),
        ("ANSI/ICC A117.1-2017 404.2.3", ["404.2.3"]),
        ("NFPA 101 7.2.1", ["7.2.1"]),
        ("NFPA 13", []),
        ("SPRINKLERED PER NFPA 13", []),
        ("404.2.3", []),
        ('2X12 @ 16" OC', []),
        ("SECTION 1010.1.1", ["1010.1.1"]),
        ("PER ADA 404.2.3 AND ADA 404.2.3.", ["404.2.3"]),
        ('IBC 1011.5.2 RISERS 7" MAX', ["1011.5.2"]),
        ("IBC 2018 SECTION 1010.1.1", ["1010.1.1"]),
        ("IBC 2018", []),
        ("ADA 404", ["404"]),
        ("ADA 4", []),
    ],
)
def test_parse_citations(text, want):
    assert parse_citations(text) == want


def test_sheet_mentions_need_the_registry():
    registry = {"A5.1": "ENLARGED PLANS", "A8.1": "DETAILS"}
    assert parse_sheet_mentions("SEE A5.1 FOR DETAILS", registry) == ["A5.1"]
    assert parse_sheet_mentions("SEE A5.1 AND A9.9", registry) == ["A5.1"]
    assert parse_sheet_mentions("SEE A5.1 FOR DETAILS", {}) == []
    assert parse_sheet_mentions("ICC A117.1 COMPLIANT", registry) == []
