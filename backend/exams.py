"""Live exam rooms: proctors create and monitor, students join with a code and answer under a timer."""
from __future__ import annotations

import csv
import hashlib
import hmac
import html
import io
import json
import os
import random
import secrets
import time
import uuid
import threading
from datetime import timedelta

from flask import Response, jsonify, render_template, request

from .engine.pdfs import certificate_pdf, exam_report_pdf
from .engine.proctor import (EVENT_TYPES, effective, fast_answer, group_alerts, live_summary, now_utc, parse_ts,
                             risk, similarity_alerts)

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I confusion
MAX_EVENTS = 300
PASS_MARK = int(os.getenv("CERT_PASS_MARK", "60"))   # minimum average for a certificate
STREAM_SECONDS, STREAM_TICK, STREAM_REFRESH = 600, 2, 10


def init_exams(app, db, scorer, error, limited, check_answer, current_user, login_required):
    pub = lambda: {qid: scorer.public(qid) for qid in scorer.bank}  # noqa: E731
    alert_cache: dict[str, tuple[int, list]] = {}
    rtc_lock = threading.Lock()
    rtc_queues: dict[tuple[str, str, int], list[dict]] = {}

    def new_code() -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
            if not db.code_exists(code):
                return code

    def exam_view(e: dict, proctor: bool = False) -> dict:
        v = {"id": e["id"], "title": e["title"], "duration_min": e["duration_min"], "status": e["status"],
             "total": len(e["plan"]), "show_results": e["show_results"], "camera": e["camera"],
             "created_at": e["created_at"]}
        if proctor:
            v["code"] = e["code"]
            v["joined"], v["submitted"] = e.get("joined", 0), e.get("submitted", 0)
        return v

    def own_exam(exam_id: str, user: dict):
        e = db.get_exam(exam_id)
        if not e or e["proctor_id"] != user["id"]:
            return None
        return e

    def order_for(e: dict, uid: int) -> list[str]:
        order = list(e["plan"])
        random.Random(f"{e['id']}:{uid}").shuffle(order)  # each student sees a different order
        return order

    def student_state(e: dict, user: dict) -> dict:
        part = db.get_participant(e["id"], user["id"])
        order = order_for(e, user["id"])
        deadline = parse_ts(part["started_at"]) + timedelta(minutes=e["duration_min"])
        remaining = max(0, int((deadline - now_utc()).total_seconds()))
        finished = bool(part["finished_at"])
        if not finished and (remaining == 0 or e["status"] == "closed" or part["position"] >= len(order)):
            db.finish_participant(e["id"], user["id"]); finished = True
        pos = part["position"]
        q = None if finished or pos >= len(order) else pub()[order[pos]]
        return {"exam": exam_view(e), "position": min(pos, len(order)), "total": len(order),
                "remaining_seconds": 0 if finished else remaining, "done": finished or q is None, "question": q,
                "released": e["show_results"]}

    # ------------------------------------------------------------------ pages
    @app.get("/proctor")
    @login_required("proctor", page=True)
    def proctor_page():
        return render_template("proctor.html")

    @app.get("/exam")
    @login_required("student", page=True)
    def exam_page():
        return render_template("exam.html")

    # ------------------------------------------------------------------ proctor: create / list / control
    @app.post("/api/exams")
    @login_required("proctor")
    def create_exam():
        u, d = current_user(), request.get_json(silent=True) or {}
        title = " ".join(str(d.get("title") or "").split())[:80]
        if len(title) < 3:
            return error("Give the exam a title (at least 3 characters).")
        try:
            minutes, count = int(d.get("duration_min", 30)), int(d.get("count", 5))
        except (TypeError, ValueError):
            return error("Duration and question count must be numbers.")
        if not 5 <= minutes <= 240:
            return error("Duration must be between 5 and 240 minutes.")
        bank = {q["id"]: q for q in scorer.public_questions(u["id"])}
        if d.get("mine_only"):
            bank = {qid: q for qid, q in bank.items() if scorer.bank[qid].get("owner") == u["id"]}
            if not bank:
                return error("You have not written any questions yet.", 404)
        ids = d.get("question_ids")
        if ids:
            if not isinstance(ids, list) or len(ids) > 20 or any(i not in bank for i in ids):
                return error("Unknown question in the selection.")
            plan = list(dict.fromkeys(ids))
        else:
            cat = d.get("category") or None
            pool = [qid for qid, q in bank.items() if not cat or q["category"] == cat]
            if not pool:
                return error("No questions for that topic.", 404)
            plan = random.sample(pool, min(max(1, min(count, 15)), len(pool)))
        eid = uuid.uuid4().hex[:10]
        db.create_exam(eid, new_code(), u["id"], title, plan, minutes, bool(d.get("show_results")),
                       bool(d.get("camera")))
        return jsonify(exam_view(db.get_exam(eid), True)), 201

    @app.get("/api/exams")
    @login_required("proctor")
    def list_my_exams():
        return jsonify([exam_view(e, True) for e in db.list_exams(current_user()["id"])])

    @app.post("/api/exams/<eid>/status")
    @login_required("proctor")
    def set_status(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        status = (request.get_json(silent=True) or {}).get("status")
        if status not in ("open", "closed"):
            return error("Status must be open or closed.")
        db.set_exam_status(eid, status)
        return jsonify(exam_view(db.get_exam(eid), True))

    @app.post("/api/exams/<eid>/release")
    @login_required("proctor")
    def release(eid):
        """Show (or hide again) the results to students; certificates become available once released."""
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        db.set_show_results(eid, bool((request.get_json(silent=True) or {}).get("show", True)))
        return jsonify(exam_view(db.get_exam(eid), True))

    def live_data(e: dict) -> dict:
        names = {qid: q["question"] for qid, q in pub().items()}
        return live_summary(db.exam_participants(e["id"]), db.exam_attempts(e["id"]), db.exam_events(e["id"]),
                            len(e["plan"]), names)

    @app.get("/api/exams/<eid>/live")
    @login_required("proctor")
    def live(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        return jsonify({"exam": exam_view(e, True), **live_data(e)})

    def alerts_for(e: dict) -> list:
        attempts = db.exam_attempts(e["id"])
        cached = alert_cache.get(e["id"])
        if cached and cached[0] == len(attempts):
            return cached[1]
        users = {p["user_id"]: p["name"] for p in db.exam_participants(e["id"])}
        items = [{"question_id": a["question_id"], "question": a["question"], "user_id": a["user_id"],
                  "name": users.get(a["user_id"], "?"), "answer": a["answer"]} for a in attempts]
        alerts = group_alerts(similarity_alerts(items, scorer.hub.embedder.sim_matrix))
        alert_cache[e["id"]] = (len(attempts), alerts)
        return alerts

    @app.get("/api/exams/<eid>/alerts")
    @login_required("proctor")
    def alerts(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        return jsonify({"alerts": alerts_for(e)})

    @app.get("/api/exams/<eid>/results")
    @login_required("proctor")
    def results(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        data = live_data(e)
        ranked = sorted((p for p in data["participants"] if p["average"] is not None), key=lambda p: -p["average"])
        sections: dict[str, list[int]] = {}
        for p in ranked:
            sections.setdefault(p["section"] or "-", []).append(p["average"])
        return jsonify({"exam": exam_view(e, True), "leaderboard": ranked, "stats": data["stats"],
                        "sections": [{"section": s, "average": round(sum(v) / len(v)), "students": len(v)}
                                     for s, v in sorted(sections.items())],
                        "questions": data["questions"], "histogram": data["histogram"], "alerts": alerts_for(e)})

    @app.get("/api/exams/<eid>/student/<int:uid>")
    @login_required("proctor")
    def student_detail(eid, uid):
        e = own_exam(eid, current_user())
        part = db.get_participant(eid, uid) if e else None
        if not part:
            return error("Student not found in this exam.", 404)
        u = db.get_user(uid)
        att = [a for a in db.exam_attempts(eid) if a["user_id"] == uid]
        events = db.exam_events(eid, uid)
        counts: dict[str, int] = {}
        camera_status = "not_checked"
        for ev in events:
            counts[ev["type"]] = counts.get(ev["type"], 0) + 1
            if ev["type"] in ("camera_on", "camera_off"):
                camera_status = "on" if ev["type"] == "camera_on" else "off"
        return jsonify({
            "student": {k: u[k] for k in ("id", "name", "username", "reg_no", "section", "program")},
            "started_at": part["started_at"], "finished_at": part["finished_at"], "risk": risk(counts), "camera": camera_status,
            "events": [{"type": ev["type"], "at": ev["created_at"]} for ev in events[-60:]],
            "attempts": [{"id": a["id"], "question": a["question"], "category": a["category"], "answer": a["answer"],
                          "auto": a["overall"], "final": a["final_score"], "note": a["note"], "band": a["band"],
                          "seconds": a["seconds"], "gaps": a["gaps"],
                          "dims": {k: a[k] for k in ("relevance", "completeness", "correctness", "terminology", "clarity")}}
                         for a in att]})

    @app.post("/api/exams/<eid>/override")
    @login_required("proctor")
    def override(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        d = request.get_json(silent=True) or {}
        try:
            aid, score = int(d.get("attempt_id")), d.get("score")
            score = None if score in (None, "") else int(score)
        except (TypeError, ValueError):
            return error("attempt_id and score must be numbers.")
        if score is not None and not 0 <= score <= 100:
            return error("Score must be between 0 and 100.")
        note = " ".join(str(d.get("note") or "").split())[:300] or None
        if not db.set_final(aid, eid, score, note):
            return error("Answer not found in this exam.", 404)
        return jsonify({"ok": True, "final": score})

    @app.get("/api/exams/<eid>/export.csv")
    @login_required("proctor")
    def export(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        users = {p["user_id"]: p for p in db.exam_participants(eid)}
        counts: dict[int, dict] = {}
        for ev in db.exam_events(eid):
            c = counts.setdefault(ev["user_id"], {})
            c[ev["type"]] = c.get(ev["type"], 0) + 1
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["username", "name", "reg_no", "section", "program", "question", "auto_score", "final_score",
                    "seconds", "integrity_risk", "teacher_note", "answer"])
        safe = lambda v: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v  # noqa: E731
        for a in db.exam_attempts(eid):
            p = users.get(a["user_id"], {})
            w.writerow([safe(x) for x in (p.get("username"), p.get("name"), p.get("reg_no"), p.get("section"),
                                          p.get("program"), a["question"], a["overall"], effective(a), a["seconds"],
                                          risk(counts.get(a["user_id"], {}))["level"], a["note"] or "", a["answer"])])
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=exam_{e['code']}.csv"})

    # ------------------------------------------------------------------ student: join / take
    @app.post("/api/exams/join")
    @login_required("student")
    def join():
        u = current_user()
        if limited(f"join:{u['id']}", 20, 60):
            return error("Too many attempts. Wait a minute.", 429)
        code = str((request.get_json(silent=True) or {}).get("code") or "").strip().upper()
        e = db.get_exam_by_code(code)
        if not e:
            return error("No exam with that code.", 404)
        if not db.get_participant(e["id"], u["id"]):
            if e["status"] != "open":
                return error("This exam is closed.", 403)
            db.join_exam(e["id"], u["id"])
        return jsonify(student_state(e, u))

    @app.get("/api/my/exams")
    @login_required("student")
    def my_exams():
        out = []
        for e in db.exams_for_student(current_user()["id"]):
            out.append({**exam_view(e), "answered": e["position"], "finished": bool(e["p_finished"]) or e["status"] == "closed"})
        return jsonify(out)

    def joined_exam(eid: str):
        u = current_user()
        e = db.get_exam(eid)
        if not e or not db.get_participant(eid, u["id"]):
            return None, None
        return e, u

    @app.get("/api/exams/<eid>/state")
    @login_required("student")
    def state(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        db.touch_participant(eid, u["id"])
        return jsonify(student_state(e, u))

    @app.post("/api/exams/<eid>/answer")
    @login_required("student")
    def answer(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        if limited(f"ans:{u['id']}", 30, 60):
            return error("Too many requests. Wait a moment.", 429)
        st = student_state(e, u)
        if st["done"]:
            return error("This exam has ended for you.", 409)
        d = request.get_json(silent=True) or {}
        text, bad = check_answer(d)
        if bad:
            return bad
        q = scorer.bank[st["question"]["id"]]
        result = scorer.evaluate(text, q)
        sec = d.get("seconds")
        sec = int(sec) if isinstance(sec, (int, float)) and 0 <= sec < 7200 else None
        db.add_attempt(f"u{u['id']}", q["id"], result, text, eid, sec)
        if fast_answer(len(text.split()), sec):
            db.add_event(eid, u["id"], "fast_answer")
        pos = st["position"] + 1
        db.advance_participant(eid, u["id"], pos, pos >= st["total"])
        nxt = student_state(e, u)
        if e["show_results"]:  # otherwise the score stays hidden until the proctor releases it
            nxt["score"], nxt["grade"] = result["overall"], result["grade"]
        return jsonify(nxt)

    @app.post("/api/exams/<eid>/finish")
    @login_required("student")
    def finish(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        db.finish_participant(eid, u["id"])
        return jsonify(student_state(e, u))

    @app.post("/api/exams/<eid>/event")
    @login_required("student")
    def event(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        etype = (request.get_json(silent=True) or {}).get("type")
        if etype == "heartbeat":
            db.touch_participant(eid, u["id"])
        elif etype in EVENT_TYPES - {"fast_answer"} and db.count_events(eid, u["id"]) < MAX_EVENTS:
            db.add_event(eid, u["id"], etype)
            db.touch_participant(eid, u["id"])
        else:
            return error("Unknown event.")
        return jsonify({"ok": True})

    @app.post("/api/exams/<eid>/rtc/signal")
    @login_required()
    def rtc_signal_send(eid):
        e = db.get_exam(eid)
        u = current_user()
        if not e:
            return error("Exam not found.", 404)
        d = request.get_json(silent=True) or {}
        kind = d.get("kind")
        payload = d.get("payload")
        session_id = d.get("session")
        if kind not in ("offer", "answer") or not isinstance(payload, dict) or not isinstance(session_id, str) or not 1 <= len(session_id) <= 120:
            return error("Invalid WebRTC signal.")

        if u["role"] == "student":
            part = db.get_participant(eid, u["id"])
            if not part:
                return error("You have not joined this exam.", 404)
            key = (eid, "proctor", e["proctor_id"])
            message = {"from": u["id"], "kind": kind, "payload": payload, "session": session_id}
        elif u["role"] == "proctor":
            if e["proctor_id"] != u["id"]:
                return error("Exam not found.", 404)
            student_id = d.get("to")
            if not isinstance(student_id, int) or not db.get_participant(eid, student_id):
                return error("Student not found in this exam.", 404)
            key = (eid, "student", student_id)
            message = {"from": u["id"], "kind": kind, "payload": payload, "session": session_id}
        else:
            return error("Not allowed.", 403)

        with rtc_lock:
            rtc_queues.setdefault(key, []).append(message)
            if len(rtc_queues[key]) > 200:
                rtc_queues[key] = rtc_queues[key][-200:]
        return jsonify({"ok": True})

    @app.get("/api/exams/<eid>/rtc/signal")
    @login_required()
    def rtc_signal_receive(eid):
        e = db.get_exam(eid)
        u = current_user()
        if not e:
            return error("Exam not found.", 404)
        if u["role"] == "student":
            part = db.get_participant(eid, u["id"])
            if not part:
                return error("You have not joined this exam.", 404)
            key = (eid, "student", u["id"])
        elif u["role"] == "proctor":
            if e["proctor_id"] != u["id"]:
                return error("Exam not found.", 404)
            key = (eid, "proctor", u["id"])
        else:
            return error("Not allowed.", 403)
        with rtc_lock:
            messages = rtc_queues.pop(key, [])
        return jsonify({"messages": messages})

    @app.get("/api/exams/<eid>/rtc/config")
    @login_required()
    def rtc_config(eid):
        e = db.get_exam(eid)
        u = current_user()
        if not e:
            return error("Exam not found.", 404)
        if u["role"] == "student":
            if not db.get_participant(eid, u["id"]):
                return error("You have not joined this exam.", 404)
        elif e["proctor_id"] != u["id"]:
            return error("Exam not found.", 404)

        servers = [
            {"urls": "stun:stun.l.google.com:19302"},
            {"urls": "stun:stun.cloudflare.com:3478"},
        ]
        turn_urls = [url.strip() for url in os.getenv("RTC_TURN_URLS", "").split(",") if url.strip()]
        if turn_urls:
            turn = {"urls": turn_urls}
            username = os.getenv("RTC_TURN_USERNAME")
            credential = os.getenv("RTC_TURN_CREDENTIAL")
            if username and credential:
                turn.update({"username": username, "credential": credential})
            servers.append(turn)
        return jsonify({"iceServers": servers})

    @app.get("/api/exams/<eid>/my-result")
    @login_required("student")
    def my_result(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        st = student_state(e, u)
        if not st["done"]:
            return error("Finish the exam first.", 409)
        if not e["show_results"]:
            return jsonify({"released": False, "title": e["title"]})
        att = [a for a in db.exam_attempts(eid) if a["user_id"] == u["id"]]
        scores = [effective(a) for a in att]
        avg = round(sum(scores) / len(scores)) if scores else None
        return jsonify({"released": True, "title": e["title"], "average": avg,
                        "certificate": avg is not None and avg >= PASS_MARK,
                        "items": [{"question": a["question"], "score": effective(a), "missed": a["gaps"], "note": a["note"]}
                                  for a in att]})

    # ------------------------------------------------------------------ live push (Server-Sent Events)
    @app.get("/api/exams/<eid>/stream")
    @login_required("proctor")
    def stream(eid):
        """Push the live board whenever something changes (and every 10 s so 'seen' stays fresh).

        The browser falls back to polling /live if this connection drops. Each open stream holds one
        server thread for up to 10 minutes, then the browser reconnects automatically.
        """
        if not own_exam(eid, current_user()):
            return error("Exam not found.", 404)
        once = request.args.get("once") == "1"

        def payload() -> dict:
            e = db.get_exam(eid)
            return {"exam": exam_view(e, True), **live_data(e)}

        def signature(p: dict) -> str:  # ignore the always-moving 'seen' counters
            q = json.loads(json.dumps(p))
            for row in q["participants"]:
                row.pop("last_seen_sec", None)
            return json.dumps(q, sort_keys=True)

        def gen():
            last_sig, last_push, started = None, 0.0, time.time()
            while time.time() - started < STREAM_SECONDS:
                p = payload()
                sig = signature(p)
                if sig != last_sig or time.time() - last_push >= STREAM_REFRESH:
                    yield f"data: {json.dumps(p)}\n\n"
                    last_sig, last_push = sig, time.time()
                else:
                    yield ": ping\n\n"
                if once:
                    return
                time.sleep(STREAM_TICK)

        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ PDFs and certificate verification
    def sign(eid: str, uid: int) -> str:
        return hmac.new(app.secret_key.encode(), f"{eid}:{uid}".encode(), hashlib.sha256).hexdigest()[:16]

    @app.get("/api/exams/<eid>/report.pdf")
    @login_required("proctor")
    def report_pdf(eid):
        e = own_exam(eid, current_user())
        if not e:
            return error("Exam not found.", 404)
        data = live_data(e)
        ranked = sorted((p for p in data["participants"] if p["average"] is not None), key=lambda p: -p["average"])
        sections: dict[str, list[int]] = {}
        for p in ranked:
            sections.setdefault(p["section"] or "-", []).append(p["average"])
        pdf = exam_report_pdf(exam=exam_view(e, True), stats=data["stats"], leaderboard=ranked, questions=data["questions"],
                              sections=[{"section": k, "students": len(v), "average": round(sum(v) / len(v))} for k, v in sorted(sections.items())],
                              alerts=alerts_for(e), generated=now_utc().strftime("%Y-%m-%d %H:%M UTC"))
        return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename=report_{e['code']}.pdf"})

    @app.get("/api/exams/<eid>/certificate")
    @login_required("student")
    def certificate(eid):
        e, u = joined_exam(eid)
        if not e:
            return error("You have not joined this exam.", 404)
        if not student_state(e, u)["done"]:
            return error("Finish the exam first.", 409)
        if not e["show_results"]:
            return error("Your proctor has not released the results yet.", 403)
        scores = [effective(a) for a in db.exam_attempts(eid) if a["user_id"] == u["id"]]
        avg = round(sum(scores) / len(scores)) if scores else 0
        if avg < PASS_MARK:
            return error(f"A certificate needs an average of at least {PASS_MARK}.", 403)
        code = f"{eid}-{u['id']}-{sign(eid, u['id'])}"
        pdf = certificate_pdf(name=u["name"], reg_no=u["reg_no"], section=u["section"], exam_title=e["title"], score=avg,
                              issued=now_utc().strftime("%d %B %Y"), code=code,
                              verify_url=request.host_url.rstrip("/") + "/verify/" + code)
        return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f"attachment; filename=certificate_{e['code']}.pdf"})

    @app.get("/verify/<code>")
    def verify(code):
        """Public page: anyone holding the code can confirm the certificate is genuine."""
        try:
            eid, uid_s, sig = code.rsplit("-", 2)
            uid = int(uid_s)
        except ValueError:
            return error("Invalid certificate code.", 404)
        e, u = db.get_exam(eid), db.get_user(uid)
        if not (e and u and hmac.compare_digest(sig, sign(eid, uid)) and e["show_results"]):
            return error("Certificate not found or not valid.", 404)
        scores = [effective(a) for a in db.exam_attempts(eid) if a["user_id"] == uid]
        avg = round(sum(scores) / len(scores)) if scores else 0
        if avg < PASS_MARK:
            return error("Certificate not found or not valid.", 404)
        body = (f"<h1>Certificate is valid</h1><p><b>{html.escape(u['name'])}</b>"
                f"{' (' + html.escape(u['reg_no']) + ')' if u['reg_no'] else ''} completed "
                f"<b>{html.escape(e['title'])}</b> with a score of <b>{avg}/100</b>.</p>")
        return Response(f"<!doctype html><meta charset=utf-8><title>Certificate check</title>"
                        f"<body style='font:16px system-ui;max-width:560px;margin:60px auto;padding:0 20px'>{body}</body>", mimetype="text/html")
