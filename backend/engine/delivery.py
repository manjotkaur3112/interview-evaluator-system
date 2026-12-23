"""Communication score: how confident and fluent an answer sounds, separate from whether it is correct.

Pure rule-based NLP (regular expressions plus small lexicons), so it works offline and every flag can
be explained to the student. Four parts, each 0-100:

  confidence  hedging language ("I think", "maybe", "not sure")
  fluency     filler words and disfluencies ("um", "you know", "basically")
  grammar     high-precision mistakes (lowercase "i", repeated words, "should of", run-on sentences)
  directness  does the answer start with the point instead of a hedge or filler

It is reported next to the main score and never changes it.
"""
from __future__ import annotations

import re

from .text import clamp, regex_sentences

MIN_WORDS = 12  # below this the percentages are meaningless

HEDGES = ["i think", "i guess", "i believe", "i feel like", "i'm not sure", "i am not sure", "not sure",
          "i don't know", "i do not know", "maybe", "perhaps", "probably", "kind of", "sort of", "might be",
          "could be", "something like", "or something", "pretty much", "if i remember correctly", "i hope",
          "i suppose", "i assume", "not really sure", "somehow"]
FILLERS = ["um", "umm", "uh", "uhh", "er", "hmm", "you know", "i mean", "basically", "actually", "literally",
           "honestly", "so yeah", "yeah", "okay so", "stuff", "things like that", "and all", "and so on"]
# "like" is only a filler when it sits between commas or opens a sentence ("..., like, it stores...").
LIKE_FILLER = re.compile(r"(?:(?<=\s)like(?=\s*,)|(?<=,)\s*like\b|(?:^|(?<=[.!?])\s+)like\s*,)", re.I)
# "well" is a filler only as a sentence opener ("Well, it stores..."), never in "works well".
WELL_FILLER = re.compile(r"(?:^|(?<=[.!?])\s+)well\s*,", re.I)
INFORMAL = {"alot": "a lot", "dont": "don't", "cant": "can't", "wont": "won't", "doesnt": "doesn't", "didnt": "didn't",
            "isnt": "isn't", "arent": "aren't", "wasnt": "wasn't", "thats": "that's", "ive": "I've",
            "gonna": "going to", "wanna": "want to"}
OF_ERRORS = re.compile(r"\b(should|could|would|must)\s+of\b", re.I)
REPEAT = re.compile(r"\b(\w+)(\s+\1\b)+", re.I)
REPEAT_OK = {"had", "that", "is", "very", "so", "no"}  # legitimate or emphatic doublings
LOWER_I = re.compile(r"(?<![\w'])i(?![\w'])")
SPACE_BEFORE_PUNCT = re.compile(r"\s+[,.;:!?](?=\s|$)")


def _phrase_re(phrase: str) -> re.Pattern:
    return re.compile(r"(?<![\w'])" + r"\s+".join(re.escape(w) for w in phrase.split()) + r"(?![\w'])", re.I)


_HEDGE_RES = [(h, _phrase_re(h)) for h in sorted(HEDGES, key=len, reverse=True)]
_FILLER_RES = [(f, _phrase_re(f)) for f in sorted(FILLERS, key=len, reverse=True)]


def _find(regs, text: str, kind: str, tip: str) -> list[dict]:
    spans = []
    for name, rx in regs:
        for m in rx.finditer(text):
            spans.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": kind, "tip": tip})
    return spans


def _drop_overlaps(spans: list[dict]) -> list[dict]:
    """Keep the first of any overlapping flags (longer phrase wins on a tie)."""
    out: list[dict] = []
    for s in sorted(spans, key=lambda s: (s["start"], -(s["end"] - s["start"]))):
        if not out or s["start"] >= out[-1]["end"]:
            out.append(s)
    return out


def grammar_issues(text: str, sentences: list[str]) -> list[dict]:
    """High-precision, rule-based checks. Deliberately conservative: a false alarm costs trust."""
    issues = []
    for m in LOWER_I.finditer(text):
        issues.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "grammar", "tip": 'Write the pronoun "I" with a capital letter.'})
    for m in REPEAT.finditer(text):
        if m.group(1).lower() not in REPEAT_OK:
            issues.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "grammar", "tip": f'Repeated word "{m.group(1)}".'})
    for m in OF_ERRORS.finditer(text):
        issues.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "grammar", "tip": f'Say "{m.group(1)} have", not "{m.group(1)} of".'})
    for m in re.finditer(r"(?<![\w'])(" + "|".join(INFORMAL) + r")(?![\w'])", text, re.I):
        fix = INFORMAL[m.group(1).lower()]
        issues.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "grammar",
                       "tip": f'Informal or missing apostrophe: use "{fix}".'})
    for m in SPACE_BEFORE_PUNCT.finditer(text):
        issues.append({"start": m.start(), "end": m.end(), "text": m.group(0), "kind": "grammar", "tip": "Remove the space before the punctuation mark."})
    pos = 0
    for s in sentences:  # capital letter at the start of each sentence
        i = text.find(s, pos)
        if i < 0:
            continue
        pos = i + len(s)
        first = next((c for c in s if c.isalpha()), "")
        after_abbrev = bool(re.search(r"(?:\b\w\.|\b(?:e\.g|i\.e|etc|vs|approx|fig)\.)\s*$", text[max(0, i - 8):i]))
        if first and first.islower() and not after_abbrev and not s.lstrip().startswith(("e.g", "i.e")):
            j = i + s.index(first)
            issues.append({"start": j, "end": j + 1, "text": first, "kind": "grammar", "tip": "Start the sentence with a capital letter."})
        if len(s.split()) > 40:
            issues.append({"start": i, "end": min(i + 40, pos), "text": s[:40] + "...", "kind": "grammar",
                           "tip": f"Run-on sentence of {len(s.split())} words. Split it in two."})
    return issues


def _band(score: int) -> str:
    return ("Confident and fluent" if score >= 85 else "Mostly confident" if score >= 70
            else "Somewhat hesitant" if score >= 50 else "Very hesitant")


def score_delivery(answer: str) -> dict:
    """Return {score, label, parts, counts, flags, tips} or {score: None, note} for very short answers."""
    words = re.findall(r"[A-Za-z0-9'+#-]+", answer)
    n = len(words)
    if n < MIN_WORDS:
        return {"score": None, "note": f"Write at least {MIN_WORDS} words to get a delivery score.", "flags": [], "tips": []}
    sentences = regex_sentences(answer)

    hedges = _find(_HEDGE_RES, answer, "hedge", "Hedging makes you sound unsure. State it directly, or say what you would check.")
    fillers = _find(_FILLER_RES, answer, "filler", "Filler word. Pause silently instead.")
    for m in WELL_FILLER.finditer(answer):
        raw = m.group(0)
        lead = len(raw) - len(raw.lstrip())
        fillers.append({"start": m.start() + lead, "end": m.start() + lead + 4, "text": raw.strip()[:4], "kind": "filler",
                        "tip": 'Opening with "well" delays the answer. Start with the point.'})
    for m in LIKE_FILLER.finditer(answer):  # trim the whitespace the pattern may include so offsets match the text
        raw = m.group(0)
        lead, trail = len(raw) - len(raw.lstrip()), len(raw) - len(raw.rstrip())
        fillers.append({"start": m.start() + lead, "end": m.end() - trail, "text": raw.strip(), "kind": "filler",
                        "tip": '"like" used as filler. Pause silently instead.'})
    grammar = grammar_issues(answer, sentences)
    flags = _drop_overlaps(hedges + fillers + grammar)
    counts = {k: sum(f["kind"] == k for f in flags) for k in ("hedge", "filler", "grammar")}

    per100 = lambda c: c / n * 100  # noqa: E731
    confidence = clamp(1 - per100(counts["hedge"]) * 0.09)
    fluency = clamp(1 - per100(counts["filler"]) * 0.08)
    grammar_part = clamp(1 - per100(counts["grammar"]) * 0.07)
    opening = " ".join(w.lower() for w in words[:6])
    weak_open = any(rx.search(opening) for _, rx in _HEDGE_RES + _FILLER_RES) or opening.startswith(("so ", "well ", "yeah"))
    directness = 0.4 if weak_open else 1.0

    score = round(100 * (0.35 * confidence + 0.25 * fluency + 0.25 * grammar_part + 0.15 * directness))
    tips = []
    if counts["hedge"]:
        tips.append(f"You used {counts['hedge']} hedging phrase(s). Replace \"I think it is X\" with \"It is X\", and mention a caveat only if it matters.")
    if counts["filler"]:
        tips.append(f"{counts['filler']} filler word(s). In an interview a short silent pause sounds more confident.")
    if counts["grammar"]:
        tips.append(f"{counts['grammar']} grammar or style slip(s). Re-read the highlighted spots.")
    if weak_open:
        tips.append("Open with the answer itself, for example \"A transaction is...\", before adding detail.")
    return {"score": score, "label": _band(score),
            "parts": {"confidence": round(confidence * 100), "fluency": round(fluency * 100),
                      "grammar": round(grammar_part * 100), "directness": round(directness * 100)},
            "counts": counts, "flags": flags[:40], "tips": tips[:4], "words": n}
