"""Named entities and technical-term highlighting for an answer.

With spaCy and en_core_web_sm installed it uses the statistical NER model (organisations, products,
languages, ...) and noun chunks. Without spaCy it falls back to rules that suit technical answers:
acronyms (ACID, SQL), CamelCase (HashMap), snake_case and code-like tokens, and mid-sentence proper
nouns. Terms the reference answer expects are always highlighted, whichever engine is active.

Each span is {start, end, text, kind} with kind in:
  expected  a term the ideal answer uses (green in the UI)
  entity    a named entity or acronym (blue)
  term      another technical term or noun phrase (purple)
"""
from __future__ import annotations

import re
from functools import lru_cache

from .keypoints import salient_terms
from .text import STOPWORDS, stem, tokenize

PRIORITY = {"expected": 0, "entity": 1, "term": 2}
ENTITY_LABELS = {"ORG", "PRODUCT", "PERSON", "GPE", "LANGUAGE", "WORK_OF_ART", "FAC", "NORP", "EVENT", "LAW"}
COMMON_CAPS = {"I", "A", "OK", "AM", "PM", "IT", "US", "UK", "OR", "AND", "THE", "IS", "TO", "OF", "IN", "ON", "AS", "AT"}

ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,7}s?\b")
CAMEL = re.compile(r"\b(?:[a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{2,}[a-z][A-Za-z0-9]*)\b")
CODE = re.compile(r"`[^`\n]+`|\b\w+(?:\.\w+)+\(\)|\b[A-Za-z_]\w*\(\)|\b[A-Za-z]+(?:_[A-Za-z0-9]+)+\b")
PROPER_PHRASE = re.compile(r"(?<=[a-z,;:] )(?:[A-Z][a-z]+(?: [A-Z][a-z]+)+)")
TECH_SUFFIX = re.compile(r"\b\w{4,}(?:ization|isation|ability|ibility|ency|ance|ism|ity|ment|tion|sion|ness)\b", re.I)


@lru_cache(maxsize=1)
def get_ner_nlp():
    """spaCy pipeline with NER enabled, or None when spaCy / the model is not installed."""
    try:
        import spacy

        return spacy.load("en_core_web_sm", disable=["lemmatizer"])
    except Exception:
        return None


def _term_regex(term: str) -> re.Pattern | None:
    toks = tokenize(term)
    if not toks:
        return None
    return re.compile(r"(?<![\w])" + r"\W+".join(re.escape(stem(t)) + r"\w*" for t in toks) + r"(?![\w])", re.I)


def _rule_spans(text: str) -> list[dict]:
    spans = []
    for rx, kind in ((ACRONYM, "entity"), (PROPER_PHRASE, "entity"), (CAMEL, "term"), (CODE, "term")):
        for m in rx.finditer(text):
            word = m.group(0)
            if kind == "entity" and rx is ACRONYM and (word.upper() in COMMON_CAPS or len(word) < 2):
                continue
            spans.append({"start": m.start(), "end": m.end(), "text": word, "kind": kind})
    return spans


def _spacy_spans(doc) -> list[dict]:
    spans = []
    for ent in getattr(doc, "ents", []):
        if ent.label_ in ENTITY_LABELS:
            spans.append({"start": ent.start_char, "end": ent.end_char, "text": ent.text, "kind": "entity"})
    for chunk in getattr(doc, "noun_chunks", []):
        words = [t for t in chunk if not getattr(t, "is_stop", False) and getattr(t, "is_alpha", True)]
        if not words:
            continue
        first, last = words[0], words[-1]
        text = chunk.text[first.idx - chunk.start_char: last.idx + len(last.text) - chunk.start_char]
        if len(text) >= 4 and text.lower() not in STOPWORDS:
            spans.append({"start": first.idx, "end": last.idx + len(last.text), "text": text, "kind": "term"})
    return spans


def _resolve(spans: list[dict]) -> list[dict]:
    """No overlaps: best kind first, then the longer span, then the earlier one."""
    chosen: list[dict] = []
    for s in sorted(spans, key=lambda s: (PRIORITY[s["kind"]], -(s["end"] - s["start"]), s["start"])):
        if all(s["end"] <= c["start"] or s["start"] >= c["end"] for c in chosen):
            chosen.append(s)
    return sorted(chosen, key=lambda s: s["start"])


def highlight_terms(answer: str, question: dict, nlp=None) -> dict:
    """Spans to highlight, the expected terms found and missed, and which engine produced the spans."""
    nlp = nlp if nlp is not None else get_ner_nlp()
    engine = "rule-based"
    spans: list[dict] = []
    if nlp is not None:
        try:
            spans = _spacy_spans(nlp(answer))
            engine = "spaCy NER + noun chunks"
        except Exception:
            spans = []
    if nlp is None or not spans:
        spans = _rule_spans(answer)
    else:
        spans += [s for s in _rule_spans(answer) if s["kind"] == "term" and s["text"][:1] != "`"]  # code-like tokens too

    expected_all = salient_terms(question, limit=14)
    found, missed = [], []
    for term in expected_all:
        rx = _term_regex(term)
        hits = list(rx.finditer(answer)) if rx else []
        for m in hits:
            spans.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "expected"})
        (found if hits else missed).append(term)

    resolved = _resolve(spans)
    entities = sorted({s["text"] for s in resolved if s["kind"] == "entity"}, key=str.lower)
    return {"engine": engine, "spans": resolved[:80], "expected_found": found, "expected_missing": missed,
            "entities": entities[:12],
            "terms": sorted({s["text"].lower() for s in resolved if s["kind"] == "term"})[:12]}
