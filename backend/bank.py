"""Question-bank editor: proctors write, import and share their own interview questions."""
from __future__ import annotations

import re
import uuid

from flask import jsonify, request

from .engine.keywords import enrich_concepts, extract_keywords
from .engine.qgen import MAX_NOTES_CHARS, draft_questions

DIFFICULTIES = ("Easy", "Medium", "Hard")
MAX_PER_PROCTOR = 200


def _txt(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def clean_question(d: dict, owner: int, qid: str | None = None):
    """Validate untrusted JSON. Returns (question dict, None) or (None, error message)."""
    question, reference = _txt(d.get("question"), 1000), _txt(d.get("reference"), 1500)
    if len(question) < 10:
        return None, "The question needs at least 10 characters."
    if len(reference.split()) < 8:
        return None, "The reference answer needs at least 8 words."
    difficulty = d.get("difficulty") if d.get("difficulty") in DIFFICULTIES else "Medium"
    concepts = []
    raw = d.get("concepts") or []
    if not isinstance(raw, list) or len(raw) > 10:
        return None, "Use at most 10 key points."
    for c in raw:
        if isinstance(c, str):
            name = _txt(c, 300)
            item = {"name": name[:60], "description": name, "keywords": []}
        elif isinstance(c, dict):
            kws = c.get("keywords") if isinstance(c.get("keywords"), list) else []
            name = _txt(c.get("name"), 80)
            item = {"name": name, "description": _txt(c.get("description"), 300) or name,
                    "keywords": [k for k in (_txt(x, 40) for x in kws[:8]) if k]}
        else:
            continue
        if item["name"]:
            concepts.append(item)
    return {"id": qid or "c-" + uuid.uuid4().hex[:8], "owner": owner, "category": _txt(d.get("category"), 40) or "Custom",
            "difficulty": difficulty, "question": question, "reference": reference, "concepts": concepts,
            "shared": bool(d.get("shared"))}, None


def init_bank(app, db, scorer, error, limited, current_user, login_required):
    def with_keywords(q: dict) -> dict:
        """Fill in missing key points and keywords (RAKE + KeyBERT-style ranking) so scoring has lexical anchors."""
        q["concepts"] = enrich_concepts(q["reference"], q["concepts"], scorer.hub.embedder)
        return q

    def mine(uid: int) -> list[dict]:
        return [q for q in scorer.bank.values() if q.get("owner") == uid]

    def view(q: dict) -> dict:
        return {k: q[k] for k in ("id", "category", "difficulty", "question", "reference", "concepts", "shared")} | {
            "in_exam": db.question_in_exam(q["id"])}

    @app.get("/api/bank")
    @login_required("proctor")
    def bank_list():
        u = current_user()
        cats = sorted({q["category"] for q in scorer.public_questions(u["id"])})
        return jsonify({"mine": [view(q) for q in mine(u["id"])], "categories": cats})

    @app.post("/api/bank")
    @login_required("proctor")
    def bank_create():
        u = current_user()
        if len(mine(u["id"])) >= MAX_PER_PROCTOR:
            return error(f"You can keep up to {MAX_PER_PROCTOR} questions.")
        q, err = clean_question(request.get_json(silent=True) or {}, u["id"])
        if err:
            return error(err)
        with_keywords(q)
        db.create_question(q)
        scorer.add_question(q)
        return jsonify(view(q)), 201

    def owned(qid: str):
        q = scorer.bank.get(qid)
        return q if q and q.get("owner") == current_user()["id"] else None

    @app.put("/api/bank/<qid>")
    @login_required("proctor")
    def bank_update(qid):
        if not owned(qid):
            return error("Question not found.", 404)
        if db.question_in_exam(qid):
            return error("This question is used in an exam, so it is locked. Duplicate it to make changes.", 409)
        q, err = clean_question(request.get_json(silent=True) or {}, current_user()["id"], qid)
        if err:
            return error(err)
        with_keywords(q)
        db.update_question(q)
        scorer.add_question(q)
        return jsonify(view(q))

    @app.delete("/api/bank/<qid>")
    @login_required("proctor")
    def bank_delete(qid):
        if not owned(qid):
            return error("Question not found.", 404)
        if db.question_in_exam(qid):
            return error("This question is used in an exam, so it cannot be deleted.", 409)
        db.delete_question(qid, current_user()["id"])
        scorer.remove_question(qid)
        return jsonify({"ok": True})

    @app.post("/api/bank/generate")
    @login_required("proctor")
    def bank_generate():
        u = current_user()
        if limited(f"gen:{u['id']}", 10, 60):
            return error("Too many requests. Wait a minute.", 429)
        d = request.get_json(silent=True) or {}
        notes = str(d.get("notes") or "")
        if len(notes.split()) < 30:
            return error("Paste at least 30 words of notes.")
        if len(notes) > MAX_NOTES_CHARS:
            return error(f"Notes are limited to {MAX_NOTES_CHARS} characters. Split them into parts.")
        try:
            count = max(1, min(10, int(d.get("count", 5))))
        except (TypeError, ValueError):
            return error("count must be a number.")
        out = draft_questions(notes, count, scorer.judge)
        if out.get("mode") == "paper":  # imported questions: the proctor adds the reference answers in the editor
            drafts = []
            for d in out["drafts"]:
                q = {"category": _txt(d["category"], 40) or "Imported", "difficulty": d["difficulty"], "question": _txt(d["question"], 1000),
                     "reference": _txt(d["reference"], 1500), "concepts": []}
                if len(q["reference"].split()) >= 8:
                    with_keywords(q)
                drafts.append(q)
            return jsonify({"drafts": drafts, "engine": out["engine"], "mode": "paper",
                            "with_answers": sum(bool(d["reference"]) for d in drafts)})
        drafts = []
        for raw in out["drafts"]:  # model output is untrusted too: same validation as manual input
            if not isinstance(raw, dict):
                continue
            q, err = clean_question(raw, u["id"])
            if not err:
                with_keywords(q)
                drafts.append({k: q[k] for k in ("category", "difficulty", "question", "reference", "concepts")})
        if not drafts:
            return error("Could not find enough explanatory text. Use short paragraphs with a heading line.")
        return jsonify({"drafts": drafts, "engine": out["engine"], "mode": "notes"})

    @app.post("/api/bank/keywords")
    @login_required("proctor")
    def bank_keywords():
        """Suggest key points and keywords for a reference answer (shown in the editor before saving)."""
        u = current_user()
        if limited(f"kw:{u['id']}", 30, 60):
            return error("Too many requests. Wait a minute.", 429)
        ref = _txt((request.get_json(silent=True) or {}).get("reference"), 1500)
        if len(ref.split()) < 8:
            return error("The reference answer needs at least 8 words.")
        emb = scorer.hub.embedder
        found = extract_keywords(ref, emb, top=8)
        return jsonify({"keywords": found, "concepts": enrich_concepts(ref, [], emb),
                        "method": found[0]["method"] if found else "none"})
