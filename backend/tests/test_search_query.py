"""The full-text query a search sends to Neo4j: each word escaped, plain words
prefix-matched, the whole phrase boosted — and bounded however long the input, since
Lucene refuses a query of more than 1024 clauses (agents search too, with queries a
model wrote)."""

from __future__ import annotations

from planlint.graph.repository import MAX_SEARCH_TERMS, _lucene


def test_words_are_escaped_prefix_matched_and_the_phrase_boosted():
    assert _lucene("glazing 3/A8.1") == r'"glazing 3\/A8.1"^3 glazing* 3\/A8.1'


def test_a_long_query_keeps_a_bounded_number_of_distinct_words():
    query = _lucene("Door door DOOR " + " ".join(f"word{i % 400}" for i in range(5000)))
    assert query.count("*") == MAX_SEARCH_TERMS
    assert query.casefold().count("door*") == 1  # repeats count once, whatever their case


def test_the_phrase_keeps_the_words_as_typed():
    # repeated words count once as terms, but the boosted phrase is what was typed
    assert _lucene("door to door") == '"door to door"^3 door* to*'
