"""Auth, roles and live exam rooms."""
import os, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_engine import GOOD, WEAK, FakeNli, create_app, make_scorer  # noqa: E402

from backend.engine.proctor import (fast_answer, group_alerts, histogram, live_summary, risk, similarity_alerts)  # noqa: E402

PW = "correct-horse-1"


class ProctorLogicTests(unittest.TestCase):
    def test_risk_levels(self):
        self.assertEqual(risk({})["level"], "low")
        self.assertEqual(risk({"tab_hidden": 3})["level"], "medium")
        self.assertEqual(risk({"paste": 3})["level"], "high")

    def test_fast_answer(self):
        self.assertTrue(fast_answer(80, 5)); self.assertFalse(fast_answer(80, 60)); self.assertFalse(fast_answer(10, 1))
        self.assertFalse(fast_answer(80, None))

    def test_histogram_edges(self):
        h = histogram([0, 19, 20, 100, 99])
        self.assertEqual([b["count"] for b in h], [2, 1, 0, 0, 2])

    def test_similarity_alerts(self):
        same = "A transaction is atomic consistent isolated and durable which keeps the database correct after failures"
        items = [{"question_id": "q", "question": "Q", "user_id": 1, "name": "A", "answer": same},
                 {"question_id": "q", "question": "Q", "user_id": 2, "name": "B", "answer": same + " ok"},
                 {"question_id": "q", "question": "Q", "user_id": 3, "name": "C", "answer": "completely different words about cooking pasta and boiling water today"}]
        fake = lambda a, b: [[1.0 if i == j else 0.1 for j in range(len(b))] for i in range(len(a))]  # noqa: E731
        al = similarity_alerts(items, fake)
        self.assertEqual(len(al), 1); self.assertEqual({al[0]["a"], al[0]["b"]}, {"A", "B"})
        self.assertEqual(similarity_alerts(items[:1], fake), [])

    def test_group_alerts_merges_questions_per_pair(self):
        a = lambda q, s: {"question": q, "a": "A", "b": "B", "a_id": 1, "b_id": 2, "similarity": s}  # noqa: E731
        g = group_alerts([a("Q1", 0.92), a("Q2", 0.99), {**a("Q3", 0.95), "a": "B", "b": "A", "a_id": 2, "b_id": 1}])
        self.assertEqual(len(g), 1); self.assertEqual((g[0]["count"], g[0]["similarity"]), (3, 0.99))

    def test_live_summary_statuses(self):
        now = datetime(2026, 1, 1, 12, 0, 0)
        mk = lambda uid, seen, fin=None: {"user_id": uid, "name": f"S{uid}", "username": f"s{uid}", "reg_no": "R", "section": "K1",  # noqa: E731
                                          "program": "CSE", "last_seen": seen, "finished_at": fin}
        parts = [mk(1, "2026-01-01 11:59:50"), mk(2, "2026-01-01 11:50:00"), mk(3, "2026-01-01 11:59:00", "2026-01-01 11:58:00"), mk(4, "2026-01-01 11:59:55")]
        att = [{"user_id": 1, "overall": 80, "final_score": None, "question_id": "a", "seconds": 10},
               {"user_id": 1, "overall": 60, "final_score": 90, "question_id": "b", "seconds": 5}]
        r = live_summary(parts, att, [{"user_id": 2, "type": "paste"}] * 3, 2, {"a": "A?", "b": "B?"}, now)
        st = {p["user_id"]: p["status"] for p in r["participants"]}
        self.assertEqual(st, {1: "active", 2: "idle", 3: "submitted", 4: "joined"})
        self.assertEqual(r["participants"][0]["average"], 85)  # 80 and the overridden 90
        self.assertEqual(r["stats"]["flagged"], 1); self.assertEqual(r["stats"]["submitted"], 1)


class ExamApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(make_scorer(nli=FakeNli()), db_path=os.path.join(self.tmp.name, "t.db"))
        self.proc = self.app.test_client(); self.stu = self.app.test_client(); self.stu2 = self.app.test_client()
        self.reg(self.proc, "prof", role="proctor", proctor_code="proctor123")
        self.reg(self.stu, "asha", reg_no="12345678", section="K22", program="B.Tech CSE")
        self.reg(self.stu2, "ravi", reg_no="12345679", section="K23", program="B.Tech CSE")

    def tearDown(self): self.tmp.cleanup()

    @staticmethod
    def reg(c, username, role="student", **extra):
        return c.post("/api/auth/register", json={"username": username, "password": PW, "name": username.title() + " Kumar",
                                                   "role": role, **extra})

    def make_exam(self, **kw):
        body = {"title": "Midterm viva", "count": 3, "duration_min": 30, **kw}
        r = self.proc.post("/api/exams", json=body); self.assertEqual(r.status_code, 201, r.get_json()); return r.get_json()

    # ---- auth
    def test_register_validation_and_roles(self):
        c = self.app.test_client()
        self.assertEqual(self.reg(c, "x", reg_no="1234").status_code, 400)            # short username
        self.assertEqual(c.post("/api/auth/register", json={"username": "newbie", "password": "short", "name": "N N", "role": "student"}).status_code, 400)
        self.assertEqual(self.reg(c, "newbie", reg_no="!!", section="K1").status_code, 400)
        self.assertEqual(self.reg(c, "newbie", role="proctor", proctor_code="nope").status_code, 403)
        self.assertEqual(self.reg(c, "asha", reg_no="99999", section="K1").status_code, 409)  # duplicate
        self.assertEqual(c.post("/api/auth/register", json={"username": "newbie", "password": PW, "name": "N N", "role": "admin"}).status_code, 400)
        me = self.stu.get("/api/auth/me").get_json()["user"]
        self.assertEqual((me["role"], me["reg_no"], me["section"]), ("student", "12345678", "K22"))
        self.assertNotIn("password_hash", me)

    def test_login_logout_and_wrong_password(self):
        c = self.app.test_client()
        self.assertEqual(c.post("/api/auth/login", json={"username": "asha", "password": "bad-password"}).status_code, 401)
        self.assertEqual(c.post("/api/auth/login", json={"username": "ASHA", "password": PW}).status_code, 200)
        self.assertEqual(c.get("/api/auth/me").get_json()["user"]["username"], "asha")
        c.post("/api/auth/logout"); self.assertIsNone(c.get("/api/auth/me").get_json()["user"])

    def test_login_is_rate_limited(self):
        c = self.app.test_client()
        codes = [c.post("/api/auth/login", json={"username": "asha", "password": "wrong-pass"}).status_code for _ in range(12)]
        self.assertEqual(codes[:10], [401] * 10); self.assertEqual(codes[10], 429)

    def test_role_guards_and_pages(self):
        self.assertEqual(self.stu.post("/api/exams", json={"title": "abc"}).status_code, 403)
        self.assertEqual(self.app.test_client().post("/api/exams", json={"title": "abc"}).status_code, 401)
        self.assertEqual(self.proc.post("/api/exams/join", json={"code": "ABCDEF"}).status_code, 403)
        self.assertEqual(self.stu.get("/proctor").status_code, 302)                   # student bounced
        self.assertEqual(self.app.test_client().get("/exam").status_code, 302)        # guest -> login
        self.assertEqual(self.proc.get("/").status_code, 302)                         # proctor -> console
        self.assertEqual(self.proc.get("/proctor").status_code, 200)
        self.assertEqual(self.stu.get("/exam").status_code, 200)
        self.assertEqual(self.app.test_client().get("/login").status_code, 200)

    def test_signed_in_practice_keeps_history_under_account(self):
        self.stu.post("/api/evaluate", json={"question_id": "py-list-tuple", "answer": GOOD})
        again = self.app.test_client(); again.post("/api/auth/login", json={"username": "asha", "password": PW})
        self.assertEqual(len(again.get("/api/history").get_json()), 1)

    # ---- exam lifecycle
    def test_create_validation(self):
        self.assertEqual(self.proc.post("/api/exams", json={"title": "x"}).status_code, 400)
        self.assertEqual(self.proc.post("/api/exams", json={"title": "Okay", "duration_min": 1}).status_code, 400)
        self.assertEqual(self.proc.post("/api/exams", json={"title": "Okay", "question_ids": ["nope"]}).status_code, 400)
        self.assertEqual(self.proc.post("/api/exams", json={"title": "Okay", "category": "Nope"}).status_code, 404)
        e = self.make_exam(); self.assertEqual(len(e["code"]), 6); self.assertEqual(e["total"], 3)

    def test_join_unknown_closed_and_rejoin(self):
        e = self.make_exam()
        self.assertEqual(self.stu.post("/api/exams/join", json={"code": "ZZZZZZ"}).status_code, 404)
        r = self.stu.post("/api/exams/join", json={"code": e["code"].lower()}).get_json()
        self.assertEqual((r["position"], r["done"]), (0, False)); self.assertNotIn("reference", r["question"])
        self.assertEqual(self.stu.post("/api/exams/join", json={"code": e["code"]}).get_json()["position"], 0)  # rejoin ok
        self.proc.post(f"/api/exams/{e['id']}/status", json={"status": "closed"})
        self.assertEqual(self.stu2.post("/api/exams/join", json={"code": e["code"]}).status_code, 403)

    def test_full_exam_hides_scores_and_orders_differ(self):
        e = self.make_exam(count=3)
        a = self.stu.post("/api/exams/join", json={"code": e["code"]}).get_json()
        b = self.stu2.post("/api/exams/join", json={"code": e["code"]}).get_json()
        seen = []
        for i in range(3):
            seen.append(a["question"]["id"])
            r = self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD if i else WEAK, "seconds": 40})
            self.assertEqual(r.status_code, 200); a = r.get_json()
            self.assertNotIn("score", a)                                   # hidden until released
        self.assertTrue(a["done"]); self.assertEqual(len(set(seen)), 3)
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD}).status_code, 409)
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/my-result").get_json()["released"], False)
        self.assertIsNotNone(b["question"])

    def test_released_results_visible_to_student(self):
        e = self.make_exam(count=3, show_results=True)
        a = self.stu.post("/api/exams/join", json={"code": e["code"]}).get_json()
        r = self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD}).get_json()
        self.assertIn("score", r)
        self.stu.post(f"/api/exams/{e['id']}/finish")
        res = self.stu.get(f"/api/exams/{e['id']}/my-result").get_json()
        self.assertTrue(res["released"]); self.assertEqual(len(res["items"]), 1)
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/my-result").status_code, 200)

    def test_timer_is_enforced_server_side(self):
        e = self.make_exam(); self.stu.post("/api/exams/join", json={"code": e["code"]})
        import sqlite3
        con = sqlite3.connect(os.path.join(self.tmp.name, "t.db"))
        old = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")
        con.execute("UPDATE participants SET started_at=?", (old,)); con.commit(); con.close()
        st = self.stu.get(f"/api/exams/{e['id']}/state").get_json()
        self.assertTrue(st["done"]); self.assertEqual(st["remaining_seconds"], 0)
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD}).status_code, 409)

    def test_closing_exam_ends_it_for_students(self):
        e = self.make_exam(); self.stu.post("/api/exams/join", json={"code": e["code"]})
        self.proc.post(f"/api/exams/{e['id']}/status", json={"status": "closed"})
        self.assertTrue(self.stu.get(f"/api/exams/{e['id']}/state").get_json()["done"])

    def test_cannot_touch_unjoined_exam(self):
        e = self.make_exam()
        for path in ("state", "answer", "finish", "event", "my-result"):
            fn = self.stu.get if path in ("state", "my-result") else (lambda p, **k: self.stu.post(p, json={"answer": GOOD, "type": "paste"}))
            self.assertEqual(fn(f"/api/exams/{e['id']}/{path}").status_code, 404, path)

    # ---- proctor view
    def test_live_board_events_and_detail(self):
        e = self.make_exam(count=3)
        self.stu.post("/api/exams/join", json={"code": e["code"]}); self.stu2.post("/api/exams/join", json={"code": e["code"]})
        self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD, "seconds": 30})
        for _ in range(3): self.stu.post(f"/api/exams/{e['id']}/event", json={"type": "paste"})
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/event", json={"type": "heartbeat"}).status_code, 200)
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/event", json={"type": "fast_answer"}).status_code, 400)  # not client-reportable
        live = self.proc.get(f"/api/exams/{e['id']}/live").get_json()
        by = {p["username"]: p for p in live["participants"]}
        self.assertEqual(live["stats"]["joined"], 2)
        self.assertEqual((by["asha"]["answered"], by["asha"]["risk"]["level"], by["asha"]["section"]), (1, "high", "K22"))
        self.assertEqual(by["ravi"]["status"], "joined")
        d = self.proc.get(f"/api/exams/{e['id']}/student/{by['asha']['user_id']}").get_json()
        self.assertEqual(len(d["attempts"]), 1); self.assertEqual(d["risk"]["counts"]["paste"], 3)
        self.assertEqual(d["student"]["reg_no"], "12345678")

    def test_override_changes_average_and_validates(self):
        e = self.make_exam(count=3); self.stu.post("/api/exams/join", json={"code": e["code"]})
        self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": WEAK})
        uid = self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]["user_id"]
        aid = self.proc.get(f"/api/exams/{e['id']}/student/{uid}").get_json()["attempts"][0]["id"]
        self.assertEqual(self.proc.post(f"/api/exams/{e['id']}/override", json={"attempt_id": aid, "score": 101}).status_code, 400)
        self.assertEqual(self.proc.post(f"/api/exams/{e['id']}/override", json={"attempt_id": 9999, "score": 50}).status_code, 404)
        self.assertEqual(self.proc.post(f"/api/exams/{e['id']}/override", json={"attempt_id": aid, "score": 88, "note": "Good example"}).status_code, 200)
        live = self.proc.get(f"/api/exams/{e['id']}/live").get_json()
        self.assertEqual(live["participants"][0]["average"], 88)
        self.proc.post(f"/api/exams/{e['id']}/override", json={"attempt_id": aid, "score": None})  # clear
        self.assertNotEqual(self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]["average"], 88)

    def test_proctors_only_see_their_own_exams(self):
        e = self.make_exam()
        other = self.app.test_client(); self.reg(other, "prof2", role="proctor", proctor_code="proctor123")
        self.assertEqual(other.get("/api/exams").get_json(), [])
        for path in ("live", "results", "alerts", "export.csv"):
            self.assertEqual(other.get(f"/api/exams/{e['id']}/{path}").status_code, 404, path)
        self.assertEqual(other.post(f"/api/exams/{e['id']}/status", json={"status": "closed"}).status_code, 404)

    def test_results_leaderboard_sections_and_csv_guard(self):
        e = self.make_exam(count=3)
        for c in (self.stu, self.stu2):
            c.post("/api/exams/join", json={"code": e["code"]})
            c.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD})
        self.stu2.post(f"/api/exams/{e['id']}/answer", json={"answer": "=SUM(A1) lists are mutable and tuples are immutable sequences"})
        res = self.proc.get(f"/api/exams/{e['id']}/results").get_json()
        self.assertEqual(len(res["leaderboard"]), 2); self.assertEqual({s["section"] for s in res["sections"]}, {"K22", "K23"})
        csv_text = self.proc.get(f"/api/exams/{e['id']}/export.csv").get_data(as_text=True)
        self.assertIn("reg_no", csv_text.splitlines()[0]); self.assertIn("12345678", csv_text); self.assertIn("'=SUM", csv_text)

    def test_identical_answers_raise_similarity_alert(self):
        e = self.make_exam(question_ids=["py-list-tuple"])
        for c in (self.stu, self.stu2):
            c.post("/api/exams/join", json={"code": e["code"]})
            c.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD})
        al = self.proc.get(f"/api/exams/{e['id']}/alerts").get_json()["alerts"]
        self.assertEqual(len(al), 1); self.assertGreaterEqual(al[0]["similarity"], 0.9); self.assertEqual(al[0]["count"], 1)

    def test_my_exams_listing(self):
        e = self.make_exam(); self.stu.post("/api/exams/join", json={"code": e["code"]})
        mine = self.stu.get("/api/my/exams").get_json()
        self.assertEqual((len(mine), mine[0]["finished"]), (1, False))
        self.assertEqual(self.stu2.get("/api/my/exams").get_json(), [])


if __name__ == "__main__":
    unittest.main()
