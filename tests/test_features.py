"""Question-bank editor, notes -> questions, live stream, PDFs and certificates."""
import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_engine import GOOD, WEAK, FakeNli, create_app, make_scorer  # noqa: E402

from backend.engine.llm import parse_question_json  # noqa: E402
from backend.engine.qgen import draft_questions  # noqa: E402

PW = "correct-horse-1"
NOTES = """# Database indexing

An index is a data structure that speeds up lookups on a column at the cost of extra storage and slower writes. A B-tree index keeps keys sorted so range queries are fast. Hash indexes only support equality lookups.

Normalization vs denormalization

Normalization splits data into related tables to remove redundancy and avoid update anomalies. Denormalization duplicates some data on purpose to make reads faster, which is common in reporting systems.

tiny
"""
QUESTION = {"question": "What is a database index and when should you add one?", "category": "Databases+",
            "difficulty": "Medium", "reference": "An index is a data structure that speeds up lookups at the cost of extra storage and slower writes. "
            "B-tree indexes keep keys sorted so range queries are fast.",
            "concepts": ["Indexes speed up lookups", {"name": "Write cost", "description": "Indexes make writes slower and use extra storage", "keywords": ["slower writes"]}]}


class QgenTests(unittest.TestCase):
    def test_offline_drafts_use_headings_and_templates(self):
        r = draft_questions(NOTES, 5)
        qs = [d["question"] for d in r["drafts"]]
        self.assertEqual(r["engine"], "offline"); self.assertEqual(len(qs), 2)       # "tiny" is too short to use
        self.assertTrue(any("Database indexing" in q for q in qs))
        self.assertTrue(any(q.startswith("Explain the difference between Normalization and denormalization") for q in qs))
        self.assertTrue(all(len(d["concepts"]) >= 1 and d["reference"] for d in r["drafts"]))

    def test_count_limits_and_empty_notes(self):
        self.assertEqual(len(draft_questions(NOTES, 1)["drafts"]), 1)
        self.assertEqual(draft_questions("hello there", 3)["drafts"], [])

    def test_llm_failure_falls_back(self):
        class Broken:
            name = "x"
            def generate_questions(self, notes, count): raise RuntimeError("quota")
        self.assertEqual(draft_questions(NOTES, 2, Broken())["engine"], "offline")

    def test_parse_question_json(self):
        got = parse_question_json('Sure!\n[{"question": "Q one is long enough"}, 5, {"question": "Q2"}]')
        self.assertEqual(len(got), 2)
        for bad in ("no json", '{"a": 1}'):
            with self.assertRaises(Exception): parse_question_json(bad)


class FeatureApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "t.db")
        self.app = create_app(make_scorer(nli=FakeNli()), db_path=self.db_path)
        self.proc, self.proc2, self.stu = (self.app.test_client() for _ in range(3))
        self.reg(self.proc, "prof", role="proctor", proctor_code="proctor123")
        self.reg(self.proc2, "prof2", role="proctor", proctor_code="proctor123")
        self.reg(self.stu, "asha", reg_no="12345678", section="K22", program="CSE")

    def tearDown(self): self.tmp.cleanup()

    @staticmethod
    def reg(c, username, role="student", **extra):
        return c.post("/api/auth/register", json={"username": username, "password": PW, "name": username.title() + " Kumar", "role": role, **extra})

    def add(self, client=None, **over):
        r = (client or self.proc).post("/api/bank", json={**QUESTION, **over}); self.assertEqual(r.status_code, 201, r.get_json()); return r.get_json()

    # ---- bank editor
    def test_create_list_and_validation(self):
        q = self.add()
        self.assertEqual(self.proc.get("/api/bank").get_json()["mine"][0]["id"], q["id"])
        self.assertIn("Databases+", self.proc.get("/api/bank").get_json()["categories"])
        for bad in ({"question": "short"}, {"reference": "too few words here"}, {"concepts": ["x"] * 11}):
            self.assertEqual(self.proc.post("/api/bank", json={**QUESTION, **bad}).status_code, 400, bad)
        self.assertEqual(self.stu.post("/api/bank", json=QUESTION).status_code, 403)
        self.assertEqual(self.app.test_client().get("/api/bank").status_code, 401)

    def test_concepts_are_normalised(self):
        q = self.add()
        self.assertEqual(q["concepts"][0]["description"], "Indexes speed up lookups")
        self.assertEqual(q["concepts"][1]["keywords"], ["slower writes"])

    def test_private_until_shared(self):
        q = self.add()
        ids = lambda c: {x["id"] for x in c.get("/api/questions").get_json()}  # noqa: E731
        self.assertIn(q["id"], ids(self.proc)); self.assertNotIn(q["id"], ids(self.stu)); self.assertNotIn(q["id"], ids(self.proc2))
        self.assertEqual(self.stu.post("/api/evaluate", json={"question_id": q["id"], "answer": GOOD}).status_code, 404)
        self.proc.put(f"/api/bank/{q['id']}", json={**QUESTION, "shared": True})
        self.assertIn(q["id"], ids(self.stu))
        self.assertEqual(self.stu.post("/api/evaluate", json={"question_id": q["id"], "answer": QUESTION["reference"]}).status_code, 200)

    def test_owner_scores_their_own_question(self):
        q = self.add()
        r = self.proc.post("/api/evaluate", json={"question_id": q["id"], "answer": QUESTION["reference"]})
        self.assertEqual(r.status_code, 200); self.assertGreater(r.get_json()["overall"], 60)

    def test_only_owner_can_edit_or_delete(self):
        q = self.add()
        self.assertEqual(self.proc2.put(f"/api/bank/{q['id']}", json=QUESTION).status_code, 404)
        self.assertEqual(self.proc2.delete(f"/api/bank/{q['id']}").status_code, 404)
        self.assertEqual(self.proc.delete("/api/bank/py-list-tuple").status_code, 404)   # built-ins are read-only
        self.assertEqual(self.proc.delete(f"/api/bank/{q['id']}").status_code, 200)
        self.assertEqual(self.proc.get("/api/bank").get_json()["mine"], [])

    def test_questions_in_exams_are_locked(self):
        q = self.add()
        r = self.proc.post("/api/exams", json={"title": "Viva", "question_ids": [q["id"]], "duration_min": 30})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.proc.put(f"/api/bank/{q['id']}", json=QUESTION).status_code, 409)
        self.assertEqual(self.proc.delete(f"/api/bank/{q['id']}").status_code, 409)
        self.assertTrue(self.proc.get("/api/bank").get_json()["mine"][0]["in_exam"])

    def test_questions_survive_restart(self):
        q = self.add()
        again = create_app(make_scorer(nli=FakeNli()), db_path=self.db_path)
        c = again.test_client(); c.post("/api/auth/login", json={"username": "prof", "password": PW})
        self.assertEqual(c.get("/api/bank").get_json()["mine"][0]["id"], q["id"])

    def test_exam_with_private_question_and_mine_only(self):
        q = self.add()
        self.assertEqual(self.proc2.post("/api/exams", json={"title": "Viva", "mine_only": True}).status_code, 404)  # nothing of theirs
        self.assertEqual(self.proc2.post("/api/exams", json={"title": "Viva", "question_ids": [q["id"]]}).status_code, 400)  # not theirs
        e = self.proc.post("/api/exams", json={"title": "Viva", "mine_only": True, "count": 5, "duration_min": 30}).get_json()
        self.assertEqual(e["total"], 1)
        st = self.stu.post("/api/exams/join", json={"code": e["code"]}).get_json()
        self.assertEqual(st["question"]["id"], q["id"]); self.assertNotIn("reference", st["question"])
        r = self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": QUESTION["reference"]})
        self.assertEqual(r.status_code, 200); self.assertTrue(r.get_json()["done"])

    # ---- generate from notes
    def test_generate_drafts(self):
        r = self.proc.post("/api/bank/generate", json={"notes": NOTES, "count": 5}); d = r.get_json()
        self.assertEqual(r.status_code, 200); self.assertEqual(d["engine"], "offline"); self.assertEqual(len(d["drafts"]), 2)
        saved = self.proc.post("/api/bank", json=d["drafts"][0])               # a draft saves as-is
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(self.proc.post("/api/bank/generate", json={"notes": "too short"}).status_code, 400)
        self.assertEqual(self.proc.post("/api/bank/generate", json={"notes": "x " * 70000}).status_code, 400)
        self.assertEqual(self.stu.post("/api/bank/generate", json={"notes": NOTES}).status_code, 403)

    def test_generate_validates_model_output(self):
        class Judge:
            name = "fake-llm"
            def generate_questions(self, notes, count):
                return [{"question": "ok?"}, {**QUESTION}, "junk"]
        scorer = make_scorer(nli=FakeNli()); scorer.judge = Judge()
        app = create_app(scorer, db_path=os.path.join(self.tmp.name, "g.db")); c = app.test_client()
        self.reg(c, "gprof", role="proctor", proctor_code="proctor123")
        d = c.post("/api/bank/generate", json={"notes": NOTES}).get_json()
        self.assertEqual(d["engine"], "fake-llm"); self.assertEqual(len(d["drafts"]), 1)     # the invalid ones are dropped

    # ---- live stream
    def test_stream_sends_the_live_board(self):
        e = self.proc.post("/api/exams", json={"title": "Viva", "count": 3, "duration_min": 30}).get_json()
        self.stu.post("/api/exams/join", json={"code": e["code"]})
        r = self.proc.get(f"/api/exams/{e['id']}/stream?once=1")
        self.assertEqual(r.mimetype, "text/event-stream")
        body = r.get_data(as_text=True); self.assertTrue(body.startswith("data: "))
        data = json.loads(body[6:].split("\n\n")[0])
        self.assertEqual(data["stats"]["joined"], 1); self.assertEqual(data["participants"][0]["username"], "asha")
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/stream?once=1").status_code, 403)
        self.assertEqual(self.proc2.get(f"/api/exams/{e['id']}/stream?once=1").status_code, 404)

    # ---- PDFs and certificates
    def finished_exam(self, show=True):
        e = self.proc.post("/api/exams", json={"title": "Final viva", "count": 3, "duration_min": 30, "show_results": show}).get_json()
        self.stu.post("/api/exams/join", json={"code": e["code"]})
        self.stu.post(f"/api/exams/{e['id']}/answer", json={"answer": GOOD})
        return e

    def force_score(self, e, score):
        uid = self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]["user_id"]
        aid = self.proc.get(f"/api/exams/{e['id']}/student/{uid}").get_json()["attempts"][0]["id"]
        self.proc.post(f"/api/exams/{e['id']}/override", json={"attempt_id": aid, "score": score})

    def test_report_pdf(self):
        e = self.finished_exam()
        r = self.proc.get(f"/api/exams/{e['id']}/report.pdf")
        self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf")); self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertEqual(self.proc2.get(f"/api/exams/{e['id']}/report.pdf").status_code, 404)
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/report.pdf").status_code, 403)

    def test_certificate_rules(self):
        e = self.finished_exam(show=True); u = f"/api/exams/{e['id']}/certificate"
        self.assertEqual(self.stu.get(u).status_code, 409)                     # still writing
        self.stu.post(f"/api/exams/{e['id']}/finish")
        self.force_score(e, 40); self.assertEqual(self.stu.get(u).status_code, 403)   # below the pass mark
        self.force_score(e, 90)
        r = self.stu.get(u); self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf")); self.assertTrue(r.data.startswith(b"%PDF"))
        self.assertTrue(self.stu.get(f"/api/exams/{e['id']}/my-result").get_json()["certificate"])
        hidden = self.finished_exam(show=False); self.stu.post(f"/api/exams/{hidden['id']}/finish")
        self.assertEqual(self.stu.get(f"/api/exams/{hidden['id']}/certificate").status_code, 403)  # results not released

    def test_release_results_flow(self):
        e = self.finished_exam(show=False); self.stu.post(f"/api/exams/{e['id']}/finish"); self.force_score(e, 90)
        self.assertFalse(self.stu.get(f"/api/exams/{e['id']}/my-result").get_json()["released"])
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/release", json={}).status_code, 403)
        self.assertEqual(self.proc2.post(f"/api/exams/{e['id']}/release", json={}).status_code, 404)
        self.assertTrue(self.proc.post(f"/api/exams/{e['id']}/release", json={}).get_json()["show_results"])
        res = self.stu.get(f"/api/exams/{e['id']}/my-result").get_json()
        self.assertTrue(res["released"] and res["certificate"])
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/certificate").status_code, 200)
        self.assertFalse(self.proc.post(f"/api/exams/{e['id']}/release", json={"show": False}).get_json()["show_results"])
        self.assertEqual(self.stu.get(f"/api/exams/{e['id']}/certificate").status_code, 403)   # hidden again

    def test_certificate_verification(self):
        e = self.finished_exam(); self.stu.post(f"/api/exams/{e['id']}/finish"); self.force_score(e, 90)
        uid = self.stu.get("/api/auth/me").get_json()["user"]["id"]
        import hashlib, hmac
        sig = hmac.new(self.app.secret_key.encode(), f"{e['id']}:{uid}".encode(), hashlib.sha256).hexdigest()[:16]
        anon = self.app.test_client()
        ok = anon.get(f"/verify/{e['id']}-{uid}-{sig}")
        self.assertEqual(ok.status_code, 200); self.assertIn("Asha Kumar", ok.get_data(as_text=True)); self.assertIn("90/100", ok.get_data(as_text=True))
        for bad in (f"{e['id']}-{uid}-{'0' * 16}", f"{e['id']}-999-{sig}", "garbage", f"nope-{uid}-{sig}"):
            self.assertEqual(anon.get(f"/verify/{bad}").status_code, 404, bad)
        self.force_score(e, 30)                                                 # score dropped after issue: no longer valid
        self.assertEqual(anon.get(f"/verify/{e['id']}-{uid}-{sig}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
