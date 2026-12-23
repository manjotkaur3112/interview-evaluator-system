"""Camera-check option: server side only (the video never reaches the server)."""
import gc, os, sqlite3, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_engine import FakeNli, create_app, make_scorer  # noqa: E402

from backend.engine.proctor import EVENT_TYPES, risk  # noqa: E402

PW = "correct-horse-1"


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        self.app = create_app(make_scorer(nli=FakeNli()), db_path=self.path)
        self.proc, self.stu = self.app.test_client(), self.app.test_client()
        self.proc.post("/api/auth/register", json={"username": "prof", "password": PW, "name": "Prof P", "role": "proctor", "proctor_code": "proctor123"})
        self.stu.post("/api/auth/register", json={"username": "asha", "password": PW, "name": "Asha K", "role": "student", "reg_no": "1234567", "section": "K1"})

    def tearDown(self):
        gc.collect()
        self.tmp.cleanup()

    def exam(self, **kw):
        return self.proc.post("/api/exams", json={"title": "Camera test", "count": 3, **kw}).get_json()

    def test_flag_is_stored_and_sent_to_the_student(self):
        on, off = self.exam(camera=True), self.exam()
        self.assertTrue(on["camera"]); self.assertFalse(off["camera"])
        joined = self.stu.post("/api/exams/join", json={"code": on["code"]}).get_json()
        self.assertTrue(joined["exam"]["camera"])
        self.assertFalse(self.stu.post("/api/exams/join", json={"code": off["code"]}).get_json()["exam"]["camera"])

    def test_camera_events_count_towards_risk(self):
        e = self.exam(camera=True); self.stu.post("/api/exams/join", json={"code": e["code"]})
        for t in ("camera_on", "no_face", "multi_face", "camera_off"):
            self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/event", json={"type": t}).status_code, 200)
        self.assertEqual(self.stu.post(f"/api/exams/{e['id']}/event", json={"type": "webcam_frame"}).status_code, 400)
        live = self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]
        self.assertEqual(live["risk"]["level"], "high")
        self.assertEqual(live["risk"]["counts"], {"camera_on": 1, "no_face": 1, "multi_face": 1, "camera_off": 1})
        self.assertEqual(live["camera"], "off")
        self.stu.post(f"/api/exams/{e['id']}/event", json={"type": "camera_on"})
        live = self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]
        self.assertEqual(live["camera"], "on")

    def test_one_stray_glitch_is_only_a_minor_flag(self):
        self.assertEqual(risk({"no_face": 1})["level"], "low")
        self.assertTrue({"no_face", "multi_face", "camera_on", "camera_off"} <= EVENT_TYPES)

    def test_webrtc_signals_route_between_student_and_proctor(self):
        e = self.exam(camera=True)
        joined = self.stu.post("/api/exams/join", json={"code": e["code"]})
        self.assertEqual(joined.status_code, 200)
        student_id = self.proc.get(f"/api/exams/{e['id']}/live").get_json()["participants"][0]["user_id"]

        sent = self.stu.post(f"/api/exams/{e['id']}/rtc/signal",
                             json={"kind": "answer", "payload": {"type": "answer", "sdp": "test"}, "session": "rtc-session-1"})
        self.assertEqual(sent.status_code, 200)
        received = self.proc.get(f"/api/exams/{e['id']}/rtc/signal").get_json()
        self.assertEqual(received["messages"][0]["from"], student_id)
        self.assertEqual(received["messages"][0]["kind"], "answer")
        self.assertEqual(received["messages"][0]["session"], "rtc-session-1")

        sent = self.proc.post(f"/api/exams/{e['id']}/rtc/signal",
                              json={"kind": "offer", "payload": {"type": "offer", "sdp": "test"},
                                    "session": "rtc-session-2", "to": student_id})
        self.assertEqual(sent.status_code, 200)
        received = self.stu.get(f"/api/exams/{e['id']}/rtc/signal").get_json()
        self.assertEqual(received["messages"][0]["kind"], "offer")
        self.assertEqual(received["messages"][0]["session"], "rtc-session-2")

        invalid = self.stu.post(f"/api/exams/{e['id']}/rtc/signal",
                                json={"kind": "ice", "payload": {"candidate": "stale"}})
        self.assertEqual(invalid.status_code, 400)

    def test_rtc_config_exposes_turn_credentials_only_to_exam_members(self):
        e = self.exam(camera=True)
        self.stu.post("/api/exams/join", json={"code": e["code"]})
        with patch.dict(os.environ, {
            "RTC_TURN_URLS": "turn:relay.example.test:3478,turns:relay.example.test:5349",
            "RTC_TURN_USERNAME": "exam-user",
            "RTC_TURN_CREDENTIAL": "exam-secret",
        }):
            config = self.stu.get(f"/api/exams/{e['id']}/rtc/config")
        self.assertEqual(config.status_code, 200)
        turn = config.get_json()["iceServers"][-1]
        self.assertEqual(turn["urls"], ["turn:relay.example.test:3478", "turns:relay.example.test:5349"])
        self.assertEqual(turn["username"], "exam-user")
        self.assertEqual(turn["credential"], "exam-secret")

    def test_old_database_gets_the_new_column(self):
        con = sqlite3.connect(os.path.join(self.tmp.name, "old.db"))
        con.execute("CREATE TABLE exams (id TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, proctor_id INTEGER NOT NULL, title TEXT NOT NULL,"
                    " plan TEXT NOT NULL, duration_min INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open',"
                    " show_results INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')), closed_at TEXT)")
        con.commit(); con.close()
        from backend import db as dbmod
        dbmod.Database(os.path.join(self.tmp.name, "old.db"))
        cols = {r[1] for r in sqlite3.connect(os.path.join(self.tmp.name, "old.db")).execute("PRAGMA table_info(exams)")}
        self.assertIn("camera", cols)


if __name__ == "__main__":
    unittest.main()
