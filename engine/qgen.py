"""Draft interview questions from pasted study notes.

Offline heuristic (always available): split the notes into topic blocks and turn each into a
question, a reference answer and key points. If a Claude judge is configured it writes better drafts,
and any failure falls back to the heuristic. Drafts are only suggestions: the proctor edits and saves.
"""
from __future__ import annotations

import re

from .keypoints import auto_keypoints, split_sentences

MAX_NOTES_CHARS = 120000   # the offline method scans everything cheaply
LLM_NOTES_CHARS = 20000    # what is sent to the LLM in one request
MAX_PAPER_QUESTIONS = 40
_DEFINITION = re.compile(r"^(?P<t>[A-Z][\w\-/() ]{2,50}?)\s+(?:is|are|refers to|means|can be defined as)\b")


def _clean_heading(line: str) -> str:
    line = re.sub(r"^\s{0,3}(#{1,6}\s+|\d+[.)]\s+|[-*]\s+)", "", line).strip()
    return line.rstrip(":").strip()


def _is_heading(line: str, has_body: bool) -> bool:
    words = line.split()
    return bool(has_body and 1 <= len(words) <= 8 and not re.search(r"[.!?]$", line.strip())) or line.lstrip().startswith("#")


def _looks_like_heading(line: str) -> bool:
    return line.lstrip().startswith("#") or (len(line.split()) <= 8 and not re.search(r"[.!?]$", line.strip()))


def _blocks(notes: str) -> list[tuple[str, str]]:
    """Split notes into (heading, body). A heading line may sit above its text or alone before a blank line."""
    out, pending = [], ""
    for raw in re.split(r"\n\s*\n", notes.strip()):
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if not lines:
            continue
        if len(lines) == 1 and _looks_like_heading(lines[0]):
            pending = _clean_heading(lines[0])
            continue
        heading, pending = pending, ""
        if _is_heading(lines[0], len(lines) > 1):
            heading, lines = _clean_heading(lines[0]), lines[1:]
        out.append((heading, " ".join(ln.strip().lstrip("-*• ").strip() for ln in lines)))
    return out


def _question(topic: str, body: str) -> str:
    topic = re.sub(r"\s+", " ", topic).strip(" ?.")
    versus = re.split(r"\s+(?:vs\.?|versus)\s+", topic, flags=re.I)
    if len(versus) == 2:
        return f"Explain the difference between {versus[0]} and {versus[1]}."
    if _DEFINITION.match(body):
        return f"What is {re.sub(r'^(?:an?|the)\s+', '', topic, flags=re.I)}? Explain it in your own words."
    return f"Explain {topic} and why it matters."


_ITEM = re.compile(r"^\s*(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[.):]\s+(\S.*)$", re.I)
_ANSWER = re.compile(r"^\s*(?:(?:model\s+)?answer|ans)\s*[:.\-–]\s*(.*)$|^\s*a\s*:\s*(.*)$", re.I)
_UNIT = re.compile(r"^\s*(unit|module|chapter)\s+([IVXLC\d]+)\b", re.I)
_PART = re.compile(r"^\s*(part|section)\s+[A-Za-z0-9]\b", re.I)
_CUES = re.compile(r"\b(explain|discuss|compare|describe|examine|analy[sz]e|evaluate|justify|define|differentiate|distinguish|"
                   r"illustrate|design|recommend|state|list|identify|what|why|how|which|when|write|outline|suggest|propose|"
                   r"critically|elaborate|derive|calculate|apply|assess|summari[sz]e)\b", re.I)
_TAGS = re.compile(r"\[[^\]]*(?:marks?|CO\s?\d)[^\]]*\]|\((?:\s*\d+\s*)?marks?\)|\(\s*CO\s?\d[^)]*\)", re.I)


def parse_question_paper(text: str) -> list[dict] | None:
    """If the text is a question paper (numbered items that read like questions), return them.

    Handles "1." / "1)" / "Q1." numbering, items that continue over several lines, and "Unit I" headings
    (used as the topic). Returns None for ordinary study notes.
    """
    items: list[dict] = []
    unit, cur, last = "Imported", None, 0
    for line in text.splitlines():
        if not line.strip():
            continue
        u = _UNIT.match(line)
        if u:
            unit, cur = f"{u.group(1).title()} {u.group(2).upper()}", None
            continue
        if _PART.match(line):  # "Part A - Subjective Questions (10 Marks Each)"
            cur = None
            continue
        m = _ITEM.match(line)
        if m and cur is not None and cur.get("in_answer"):
            # inside an answer, "1." / "2." are most likely its own sub-points: only the next number
            # followed by something that reads like a question starts a new item
            body = m.group(2)
            if not (int(m.group(1)) == last + 1 and (body.rstrip().endswith("?") or _CUES.search(body))):
                cur["answer"] += " " + line.strip()
                continue
        if m:
            cur = {"unit": unit, "text": m.group(2).strip(), "answer": "", "in_answer": False}
            last = int(m.group(1))
            items.append(cur)
        elif cur is not None:
            a = _ANSWER.match(line)
            if a:  # "Answer: ..." starts the model answer for the current question
                cur["in_answer"], cur["answer"] = True, (a.group(1) or a.group(2) or "").strip()
            elif cur["in_answer"]:
                cur["answer"] += " " + line.strip()
            else:
                cur["text"] += " " + line.strip()
    seen, qs = set(), []
    for it in items:
        body = re.sub(r"\s+", " ", _TAGS.sub("", it["text"])).strip()
        if len(body.split()) >= 4 and (body.endswith("?") or _CUES.search(body)) and body.lower() not in seen:
            seen.add(body.lower())
            qs.append({"unit": it["unit"], "text": body, "answer": re.sub(r"\s+", " ", it["answer"]).strip()})
    if len(qs) < 2 or len(qs) < 0.5 * len(items):
        return None
    return qs[:MAX_PAPER_QUESTIONS]


def draft_questions(notes: str, count: int = 5, judge=None) -> dict:
    """Return {"drafts": [...], "engine": "offline" | model name, "mode": "notes" | "paper"}.

    A question paper is imported as-is: the questions are kept. Reference answers are taken from "Answer:"
    lines when the file has them, and otherwise left empty for the proctor to write (no model can know what
    the course expects).
    """
    notes = notes.strip()[:MAX_NOTES_CHARS]
    paper = parse_question_paper(notes)
    if paper:
        drafts = [{"question": q["text"][:1000], "reference": q["answer"][:1500] if len(q["answer"].split()) >= 8 else "",
                   "concepts": [], "category": q["unit"][:40],
                   "difficulty": "Hard" if len(q["text"].split()) > 60 else "Medium" if len(q["text"].split()) > 20 else "Easy"}
                  for q in paper]
        return {"drafts": drafts, "engine": "question paper import", "mode": "paper"}
    if judge is not None and hasattr(judge, "generate_questions"):
        try:
            drafts = judge.generate_questions(notes[:LLM_NOTES_CHARS], count)
            if drafts:
                return {"drafts": drafts[:count], "engine": getattr(judge, "name", "llm"), "mode": "notes"}
        except Exception as exc:  # network, quota, bad JSON: fall back quietly
            print(f"[qgen] LLM drafting failed ({type(exc).__name__}); using the offline method")

    scored = []
    for order, (heading, body) in enumerate(_blocks(notes)):
        sents = split_sentences(body, min_words=3)
        reference = " ".join(sents[:6])[:900]
        n = len(reference.split())
        if n < 15:
            continue
        m = _DEFINITION.match(body)
        topic = heading or (m.group("t") if m else " ".join(body.split()[:5]).strip(",;:"))
        concepts = [{"name": k.name, "description": k.text, "keywords": []} for k in auto_keypoints(reference)[:6]]
        scored.append((n, order, {"question": _question(topic, body), "reference": reference, "concepts": concepts,
                                  "category": "Notes", "difficulty": "Easy" if n <= 45 else "Medium" if n <= 90 else "Hard"}))
    best = sorted(scored, key=lambda t: -t[0])[:count]
    return {"drafts": [d for _, _, d in sorted(best, key=lambda t: t[1])], "engine": "offline", "mode": "notes"}
