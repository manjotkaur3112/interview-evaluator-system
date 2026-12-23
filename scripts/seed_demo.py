"""Fill the app with a realistic demo class so the proctor dashboard is not empty.

Usage:  python scripts/seed_demo.py     (then: python app.py)
Creates a proctor, 8 students, and one open exam with answers of mixed quality, one copied pair
and one student with integrity flags. Safe to run again (it adds a new exam each time).

Logins:  demo_proctor / demo-pass-123      asha / demo-pass-123   (and 7 more students, same password)
"""
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PROCTOR_CODE", "proctor123")
from backend import app as appmod  # noqa: E402

PW = "demo-pass-123"
STUDENTS = [("asha", "Asha Verma", "12301001", "K22AB"), ("ravi", "Ravi Kumar", "12301002", "K22AB"),
            ("simran", "Simran Kaur", "12301003", "K22AB"), ("arjun", "Arjun Singh", "12301004", "K22AB"),
            ("neha", "Neha Gupta", "12301005", "K23CD"), ("karan", "Karan Mehta", "12301006", "K23CD"),
            ("priya", "Priya Nair", "12301007", "K23CD"), ("dev", "Dev Sharma", "12301008", "K23CD")]
GENERIC = "It is an important concept in computer science that is used in many applications and systems today."


def sentences(t):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", t) if s.strip()]


LEADS = ["In simple terms,", "As far as I understand,", "To answer this,", "Basically,", "From what I studied,", "I would say that"]


def answer_for(ref, quality, rng):
    """Each student phrases things differently: random subset of ideas, dropped words and a lead-in."""
    parts = sentences(ref)
    if quality == "weak":
        return GENERIC if rng.random() < .5 else " ".join(parts[:1]) + " " + GENERIC
    keep = max(2, round(len(parts) * (0.9 if quality == "good" else 0.5)))
    chosen = sorted(rng.sample(range(len(parts)), min(keep, len(parts))))
    words = " ".join(parts[i] for i in chosen).split()
    words = [w for w in words if rng.random() > 0.14]        # students never copy a reference exactly
    return rng.choice(LEADS) + " " + " ".join(words)


def client(app, username, **reg):
    c = app.test_client()
    r = c.post("/api/auth/register", json={"username": username, "password": PW, **reg})
    if r.status_code == 409:
        c.post("/api/auth/login", json={"username": username, "password": PW})
    return c


def main():
    app, rng = appmod.create_app(), random.Random(7)
    prof = client(app, "demo_proctor", role="proctor", name="Dr. Gurpreet Singh", proctor_code=os.environ["PROCTOR_CODE"])
    exam = prof.post("/api/exams", json={"title": "Demo viva: mixed topics", "count": 5, "duration_min": 40, "show_results": False}).get_json()
    ref = {}
    import json
    for q in json.load(open(os.path.join(os.path.dirname(__file__), "..", "backend", "data", "questions.json"), encoding="utf-8")):
        ref[q["id"]] = q["reference"]

    plans = {"asha": ("good", 5), "ravi": ("ok", 5), "simran": ("good", 4), "arjun": ("weak", 3),
             "neha": ("ok", 4), "karan": ("good", 2), "priya": ("ok", 5), "dev": ("ok", 3)}
    copied = {}
    for user, name, reg, sec in STUDENTS:
        c = client(app, user, role="student", name=name, reg_no=reg, section=sec, program="B.Tech CSE, 2nd year")
        st = c.post("/api/exams/join", json={"code": exam["code"]}).get_json()
        quality, n = plans[user]
        for _ in range(n):
            if st.get("done"):
                break
            qid = st["question"]["id"]
            text = answer_for(ref[qid], quality, rng)
            if user == "karan":                      # copies Asha's answer word for word
                text = copied.get(qid, text)
            if user == "asha":
                copied[qid] = text
            st = c.post(f"/api/exams/{exam['id']}/answer", json={"answer": text, "seconds": rng.randint(35, 140)}).get_json()
        if user == "arjun":                          # integrity flags
            for t in ["tab_hidden"] * 4 + ["paste"] * 2 + ["copy"]:
                c.post(f"/api/exams/{exam['id']}/event", json={"type": t})
        if user == "dev":
            for t in ["tab_hidden", "tab_hidden"]:
                c.post(f"/api/exams/{exam['id']}/event", json={"type": t})
        if n >= 5 or user in ("simran",):
            c.post(f"/api/exams/{exam['id']}/finish")
    print(f"Demo ready. Exam code: {exam['code']}")
    print("Proctor login : demo_proctor / " + PW)
    print("Student login : asha / " + PW + "  (also ravi, simran, arjun, neha, karan, priya, dev)")


if __name__ == "__main__":
    main()
