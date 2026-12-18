"""SQLite persistence for attempts and progress analytics (no ORM, stdlib only)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    category TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    overall INTEGER NOT NULL,
    relevance INTEGER, completeness INTEGER, correctness INTEGER,
    terminology INTEGER, clarity INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_attempts_client ON attempts (client_id, id);
CREATE TABLE IF NOT EXISTS reviews (
    client_id TEXT NOT NULL, question_id TEXT NOT NULL,
    ease REAL NOT NULL DEFAULT 2.5, interval INTEGER NOT NULL DEFAULT 0, reps INTEGER NOT NULL DEFAULT 0,
    due TEXT NOT NULL, last_score INTEGER,
    PRIMARY KEY (client_id, question_id)
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, client_id TEXT NOT NULL, plan TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (datetime('now')), finished_at TEXT
);
"""
SCHEMA += """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'proctor')), password_hash TEXT NOT NULL,
    reg_no TEXT, section TEXT, program TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS exams (
    id TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, proctor_id INTEGER NOT NULL, title TEXT NOT NULL,
    plan TEXT NOT NULL, duration_min INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open',
    show_results INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')), closed_at TEXT,
    camera INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS participants (
    exam_id TEXT NOT NULL, user_id INTEGER NOT NULL, started_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen TEXT NOT NULL DEFAULT (datetime('now')), position INTEGER NOT NULL DEFAULT 0, finished_at TEXT,
    PRIMARY KEY (exam_id, user_id)
);
CREATE TABLE IF NOT EXISTS exam_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, exam_id TEXT NOT NULL, user_id INTEGER NOT NULL, type TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_exam ON exam_events (exam_id, user_id);
CREATE TABLE IF NOT EXISTS custom_questions (
    id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, category TEXT NOT NULL, difficulty TEXT NOT NULL,
    question TEXT NOT NULL, reference TEXT NOT NULL, concepts TEXT NOT NULL DEFAULT '[]',
    shared INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""
MIGRATIONS = {"session_id": "TEXT", "gaps": "TEXT", "band": "INTEGER", "seconds": "INTEGER",
              "final_score": "INTEGER", "note": "TEXT"}


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False) if self.path == ":memory:" else None
        with self._conn() as c:
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(attempts)")}
            for col, typ in MIGRATIONS.items():  # lightweight migration for older databases
                if col not in have:
                    c.execute(f"ALTER TABLE attempts ADD COLUMN {col} {typ}")
            if "camera" not in {r["name"] for r in c.execute("PRAGMA table_info(exams)")}:
                c.execute("ALTER TABLE exams ADD COLUMN camera INTEGER NOT NULL DEFAULT 0")

    def _conn(self) -> sqlite3.Connection:
        conn = self._memory_conn or sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def add_attempt(self, client_id: str, question_id: str, result: dict, answer: str,
                    session_id: str | None = None, seconds: int | None = None) -> int:
        dims = {d["key"]: d["score"] for d in result["dimensions"]}
        gaps = [k["name"] for k in result.get("keypoints", []) if k["status"] in ("missing", "partial", "contradicted")]
        band = (result.get("confidence") or {}).get("band")
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO attempts (client_id, question_id, category, question, answer, overall,"
                " relevance, completeness, correctness, terminology, clarity, session_id, gaps, band, seconds)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (client_id, question_id, result["category"], result["question"], answer,
                 result["overall"], dims.get("relevance"), dims.get("completeness"),
                 dims.get("correctness"), dims.get("terminology"), dims.get("clarity"),
                 session_id, json.dumps(gaps), band, seconds))
            return cur.lastrowid

    # ------------------------------------------------------------------ spaced repetition
    def get_review(self, client_id: str, question_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM reviews WHERE client_id=? AND question_id=?",
                          (client_id, question_id)).fetchone()
        return dict(r) if r else None

    def save_review(self, client_id: str, question_id: str, state: dict, score: int) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO reviews (client_id, question_id, ease, interval, reps, due, last_score)"
                      " VALUES (?,?,?,?,?,?,?) ON CONFLICT(client_id, question_id) DO UPDATE SET"
                      " ease=excluded.ease, interval=excluded.interval, reps=excluded.reps,"
                      " due=excluded.due, last_score=excluded.last_score",
                      (client_id, question_id, state["ease"], state["interval"], state["reps"],
                       state["due"], score))

    def due_reviews(self, client_id: str, today: str) -> list[dict]:
        """Questions whose review date has arrived, most overdue (then lowest score) first."""
        with self._conn() as c:
            rows = c.execute("SELECT question_id, due, last_score, reps FROM reviews"
                             " WHERE client_id=? AND due<=? ORDER BY due, last_score", (client_id, today)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ sessions
    def create_session(self, client_id: str, session_id: str, plan: list[str]) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO sessions (id, client_id, plan) VALUES (?,?,?)",
                      (session_id, client_id, json.dumps(plan)))

    def get_session(self, client_id: str, session_id: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM sessions WHERE id=? AND client_id=?", (session_id, client_id)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["plan"] = json.loads(d["plan"])
        return d

    def advance_session(self, session_id: str, position: int, finished: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE sessions SET position=?, finished_at=CASE WHEN ? THEN datetime('now') ELSE finished_at END"
                      " WHERE id=?", (position, int(finished), session_id))

    def session_attempts(self, client_id: str, session_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM attempts WHERE client_id=? AND session_id=? ORDER BY id",
                             (client_id, session_id)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["gaps"] = json.loads(d["gaps"]) if d.get("gaps") else []
            out.append(d)
        return out

    def export_rows(self, client_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT id, created_at, category, question, overall, relevance, completeness,"
                             " correctness, terminology, clarity, band, seconds, session_id, answer"
                             " FROM attempts WHERE client_id=? ORDER BY id", (client_id,)).fetchall()
        return [dict(r) for r in rows]

    def history(self, client_id: str, limit: int = 20) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, question_id, category, question, overall, relevance, completeness,"
                " correctness, terminology, clarity, created_at FROM attempts"
                " WHERE client_id=? ORDER BY id DESC LIMIT ?", (client_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def clear(self, client_id: str) -> None:
        with self._conn() as c:
            for table in ("attempts", "reviews", "sessions"):
                c.execute(f"DELETE FROM {table} WHERE client_id=?", (client_id,))

    def analytics(self, client_id: str) -> dict:
        with self._conn() as c:
            tot = c.execute("SELECT COUNT(*) n, AVG(overall) a, MAX(overall) b FROM attempts"
                            " WHERE client_id=?", (client_id,)).fetchone()
            cats = c.execute("SELECT category, COUNT(*) n, AVG(overall) avg FROM attempts"
                             " WHERE client_id=? GROUP BY category ORDER BY avg", (client_id,)).fetchall()
            trend = c.execute("SELECT overall FROM (SELECT id, overall FROM attempts WHERE client_id=?"
                              " ORDER BY id DESC LIMIT 20) ORDER BY id", (client_id,)).fetchall()
            dims = c.execute("SELECT AVG(relevance) relevance, AVG(completeness) completeness,"
                             " AVG(correctness) correctness, AVG(terminology) terminology,"
                             " AVG(clarity) clarity FROM attempts WHERE client_id=?", (client_id,)).fetchone()
        return {
            "attempts": tot["n"], "average": round(tot["a"]) if tot["a"] is not None else None,
            "best": tot["b"],
            "categories": [{"category": r["category"], "attempts": r["n"], "average": round(r["avg"])} for r in cats],
            "trend": [r["overall"] for r in trend],
            "dimensions": {k: (round(v) if v is not None else None) for k, v in dict(dims).items()},
        }

    def attempted_ids(self, client_id: str) -> dict[str, int]:
        """question_id -> latest overall score."""
        with self._conn() as c:
            rows = c.execute("SELECT question_id, overall FROM attempts WHERE client_id=? ORDER BY id",
                             (client_id,)).fetchall()
        return {r["question_id"]: r["overall"] for r in rows}

    # ------------------------------------------------------------------ users
    def create_user(self, username: str, name: str, role: str, password_hash: str,
                    reg_no: str | None = None, section: str | None = None, program: str | None = None) -> int:
        """Raises sqlite3.IntegrityError when the username is taken."""
        with self._conn() as c:
            return c.execute("INSERT INTO users (username, name, role, password_hash, reg_no, section, program)"
                             " VALUES (?,?,?,?,?,?,?)",
                             (username, name, role, password_hash, reg_no, section, program)).lastrowid

    def get_user(self, user_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        return dict(r) if r else None

    def get_user_by_username(self, username: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        return dict(r) if r else None

    # ------------------------------------------------------------------ exams
    def create_exam(self, exam_id: str, code: str, proctor_id: int, title: str, plan: list[str],
                    duration_min: int, show_results: bool, camera: bool = False) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO exams (id, code, proctor_id, title, plan, duration_min, show_results, camera)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      (exam_id, code, proctor_id, title, json.dumps(plan), duration_min, int(show_results), int(camera)))

    @staticmethod
    def _exam(r) -> dict | None:
        if not r:
            return None
        d = dict(r)
        d["plan"] = json.loads(d["plan"])
        d["show_results"] = bool(d["show_results"])
        d["camera"] = bool(d.get("camera"))
        return d

    def get_exam(self, exam_id: str) -> dict | None:
        with self._conn() as c:
            return self._exam(c.execute("SELECT * FROM exams WHERE id=?", (exam_id,)).fetchone())

    def get_exam_by_code(self, code: str) -> dict | None:
        with self._conn() as c:
            return self._exam(c.execute("SELECT * FROM exams WHERE code=?", (code,)).fetchone())

    def code_exists(self, code: str) -> bool:
        return self.get_exam_by_code(code) is not None

    def list_exams(self, proctor_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT e.*, (SELECT COUNT(*) FROM participants p WHERE p.exam_id=e.id) AS joined,"
                             " (SELECT COUNT(*) FROM participants p WHERE p.exam_id=e.id AND p.finished_at IS NOT NULL) AS submitted"
                             " FROM exams e WHERE proctor_id=? ORDER BY created_at DESC, rowid DESC", (proctor_id,)).fetchall()
        return [self._exam(r) for r in rows]

    def set_exam_status(self, exam_id: str, status: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE exams SET status=?, closed_at=CASE WHEN ?='closed' THEN datetime('now') ELSE NULL END WHERE id=?",
                      (status, status, exam_id))

    def set_show_results(self, exam_id: str, show: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE exams SET show_results=? WHERE id=?", (int(show), exam_id))

    def exams_for_student(self, user_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT e.*, p.position, p.finished_at AS p_finished FROM exams e JOIN participants p"
                             " ON p.exam_id=e.id WHERE p.user_id=? ORDER BY p.started_at DESC", (user_id,)).fetchall()
        return [self._exam(r) | {"position": r["position"], "p_finished": r["p_finished"]} for r in rows]

    # ------------------------------------------------------------------ participants and events
    def join_exam(self, exam_id: str, user_id: int) -> None:
        with self._conn() as c:
            c.execute("INSERT OR IGNORE INTO participants (exam_id, user_id) VALUES (?,?)", (exam_id, user_id))

    def get_participant(self, exam_id: str, user_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM participants WHERE exam_id=? AND user_id=?", (exam_id, user_id)).fetchone()
        return dict(r) if r else None

    def touch_participant(self, exam_id: str, user_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE participants SET last_seen=datetime('now') WHERE exam_id=? AND user_id=?", (exam_id, user_id))

    def advance_participant(self, exam_id: str, user_id: int, position: int, finished: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE participants SET position=?, last_seen=datetime('now'),"
                      " finished_at=CASE WHEN ? AND finished_at IS NULL THEN datetime('now') ELSE finished_at END"
                      " WHERE exam_id=? AND user_id=?", (position, int(finished), exam_id, user_id))

    def finish_participant(self, exam_id: str, user_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE participants SET finished_at=COALESCE(finished_at, datetime('now')) WHERE exam_id=? AND user_id=?",
                      (exam_id, user_id))

    def exam_participants(self, exam_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT p.*, u.username, u.name, u.reg_no, u.section, u.program FROM participants p"
                             " JOIN users u ON u.id=p.user_id WHERE p.exam_id=? ORDER BY u.name", (exam_id,)).fetchall()
        return [dict(r) for r in rows]

    def exam_attempts(self, exam_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM attempts WHERE session_id=? ORDER BY id", (exam_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["user_id"] = int(d["client_id"][1:]) if d["client_id"].startswith("u") and d["client_id"][1:].isdigit() else None
            d["gaps"] = json.loads(d["gaps"]) if d.get("gaps") else []
            out.append(d)
        return out

    def add_event(self, exam_id: str, user_id: int, etype: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO exam_events (exam_id, user_id, type) VALUES (?,?,?)", (exam_id, user_id, etype))

    def count_events(self, exam_id: str, user_id: int) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM exam_events WHERE exam_id=? AND user_id=?", (exam_id, user_id)).fetchone()[0]

    def exam_events(self, exam_id: str, user_id: int | None = None) -> list[dict]:
        with self._conn() as c:
            if user_id is None:
                rows = c.execute("SELECT * FROM exam_events WHERE exam_id=? ORDER BY id", (exam_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM exam_events WHERE exam_id=? AND user_id=? ORDER BY id", (exam_id, user_id)).fetchall()
        return [dict(r) for r in rows]

    def set_final(self, attempt_id: int, exam_id: str, score: int | None, note: str | None) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE attempts SET final_score=?, note=? WHERE id=? AND session_id=?",
                            (score, note, attempt_id, exam_id))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ proctor-written questions
    @staticmethod
    def _cq(r) -> dict:
        d = dict(r)
        d["concepts"], d["shared"], d["owner"] = json.loads(d["concepts"]), bool(d["shared"]), d.pop("owner_id")
        return d

    def create_question(self, q: dict) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO custom_questions (id, owner_id, category, difficulty, question, reference, concepts, shared)"
                      " VALUES (?,?,?,?,?,?,?,?)", (q["id"], q["owner"], q["category"], q["difficulty"], q["question"],
                                                    q["reference"], json.dumps(q["concepts"]), int(q["shared"])))

    def update_question(self, q: dict) -> bool:
        with self._conn() as c:
            cur = c.execute("UPDATE custom_questions SET category=?, difficulty=?, question=?, reference=?, concepts=?, shared=?"
                            " WHERE id=? AND owner_id=?", (q["category"], q["difficulty"], q["question"], q["reference"],
                                                           json.dumps(q["concepts"]), int(q["shared"]), q["id"], q["owner"]))
            return cur.rowcount > 0

    def delete_question(self, qid: str, owner_id: int) -> bool:
        with self._conn() as c:
            return c.execute("DELETE FROM custom_questions WHERE id=? AND owner_id=?", (qid, owner_id)).rowcount > 0

    def list_questions(self) -> list[dict]:
        with self._conn() as c:
            return [self._cq(r) for r in c.execute("SELECT * FROM custom_questions ORDER BY created_at, rowid").fetchall()]

    def question_in_exam(self, qid: str) -> bool:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM exams WHERE plan LIKE ?", (f'%"{qid}"%',)).fetchone()[0] > 0
