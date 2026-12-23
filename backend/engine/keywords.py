"""Keyword extraction: RAKE candidates, optionally re-ranked KeyBERT-style with the app's embedder.

RAKE (Rapid Automatic Keyword Extraction, Rose et al. 2010) finds candidate phrases by splitting text at
stopwords and punctuation, then scores each word by degree/frequency. The KeyBERT idea then ranks the
candidates by embedding similarity to the whole text and uses Maximal Marginal Relevance (MMR) so the
chosen keywords are relevant but not near-duplicates of each other.

Used to auto-fill key points and keywords when a proctor writes or generates a question.
"""
from __future__ import annotations

import re
from collections import defaultdict

import numpy as np

from .keypoints import auto_keypoints
from .text import STOPWORDS

EXTRA_STOP = {"also", "such", "more", "most", "much", "many", "some", "any", "each", "every", "other", "another",
              "used", "use", "using", "uses", "can", "may", "might", "must", "not", "no", "yes", "very", "just", "only",
              "when", "where", "which", "while", "what", "who", "how", "why", "if", "but", "because", "so", "about",
              "into", "over", "under", "between", "within", "without", "both", "either", "than", "too", "one", "two",
              "way", "ways", "thing", "things", "lot", "kind", "type", "types", "example", "examples", "e", "g",
              "usually", "often", "typically", "generally", "allows", "allow", "makes", "make", "made", "means",
              "called", "known", "like", "takes", "take", "place", "needs", "need", "whereas", "whereby", "although", "though",
              "however", "therefore", "hence", "thus", "unlike", "so", "get", "gets", "keep", "keeps", "while", "during", "after", "before", "once"}
STOP = STOPWORDS | EXTRA_STOP
SPLIT = re.compile(r"[.!?,;:()\[\]{}\n\"“”]+")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#'-]*|\d+")


def candidate_phrases(text: str, max_words: int = 4) -> list[list[str]]:
    """Runs of non-stopwords inside each clause, lowercased and capped at max_words."""
    phrases: list[list[str]] = []
    for clause in SPLIT.split(text):
        run: list[str] = []
        for w in WORD.findall(clause) + [None]:
            if w is not None and w.lower() not in STOP and not w.isdigit():
                run.append(w.lower())
                continue
            if run:
                phrases.append(run[:max_words] if len(run) <= max_words else run[:max_words])
            run = []
    return [p for p in phrases if p and len(" ".join(p)) >= 3]


def rake(text: str, top: int = 10, max_words: int = 4) -> list[tuple[str, float]]:
    """Return [(phrase, score)] best first. Score = sum over words of degree(word) / frequency(word)."""
    phrases = candidate_phrases(text, max_words)
    freq: dict[str, int] = defaultdict(int)
    degree: dict[str, int] = defaultdict(int)
    for p in phrases:
        for w in p:
            freq[w] += 1
            degree[w] += len(p)
    scores: dict[str, float] = {}
    for p in phrases:
        key = " ".join(p)
        scores[key] = max(scores.get(key, 0.0), sum(degree[w] / freq[w] for w in p))
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top]


def mmr_rank(doc: str, candidates: list[str], embedder, top: int = 6, diversity: float = 0.3) -> list[tuple[str, float]]:
    """KeyBERT-style: similarity to the document, penalising similarity to already chosen keywords."""
    if not candidates:
        return []
    to_doc = np.asarray(embedder.sim(doc, candidates), dtype=float)
    between = np.asarray(embedder.sim_matrix(candidates, candidates), dtype=float)
    chosen: list[int] = [int(to_doc.argmax())]
    while len(chosen) < min(top, len(candidates)):
        rest = [i for i in range(len(candidates)) if i not in chosen]
        best = max(rest, key=lambda i: (1 - diversity) * to_doc[i] - diversity * max(between[i][j] for j in chosen))
        chosen.append(best)
    return [(candidates[i], float(to_doc[i])) for i in chosen]


def extract_keywords(text: str, embedder=None, top: int = 6) -> list[dict]:
    """Best keywords with a 0-1 score and the method that produced them."""
    raked = rake(text, top=max(20, top * 3))
    if not raked:
        return []
    if embedder is not None:
        try:
            ranked = mmr_rank(text, [p for p, _ in raked], embedder, top)
            hi = max((s for _, s in ranked), default=0) or 1.0
            return [{"phrase": p, "score": round(max(0.0, s) / hi, 2), "method": "RAKE + KeyBERT-style MMR"} for p, s in ranked]
        except Exception:
            pass  # fall back to plain RAKE
    hi = raked[0][1] or 1.0
    return [{"phrase": p, "score": round(s / hi, 2), "method": "RAKE"} for p, s in raked[:top]]


def enrich_concepts(reference: str, concepts: list[dict], embedder=None, per: int = 3, limit: int = 8) -> list[dict]:
    """Make sure every question has key points and every key point has keywords.

    No key points given: split the reference answer into claims. Keywords missing: extract the best
    short phrases from that key point's own description, so they are words a good answer will use.
    """
    if not concepts:
        concepts = [{"name": k.name, "description": k.text, "keywords": []} for k in auto_keypoints(reference)[:limit]]
    out = []
    for c in concepts:
        c = dict(c)
        if not c.get("keywords"):
            kws = [k["phrase"] for k in extract_keywords(c.get("description") or c["name"], embedder, top=per + 2)
                   if len(k["phrase"].split()) <= 3]
            c["keywords"] = kws[:per]
        out.append(c)
    return out
