"""Pure helpers for the proctor console: integrity risk, answer-similarity alerts, live summary.

No Flask or database code here, so everything is unit-testable.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

EVENT_TYPES = {"tab_hidden", "paste", "copy", "fast_answer", "no_face", "multi_face", "camera_on", "camera_off"}
EVENT_WEIGHTS = {"tab_hidden": 1, "paste": 3, "copy": 1, "fast_answer": 3, "no_face": 2, "multi_face": 4, "camera_off": 3}
IDLE_AFTER = 90        # seconds without a heartbeat before a student shows as idle
MAX_WPM = 250          # typing faster than this on a 30+ word answer is suspicious
_WORD = re.compile(r"[a-z0-9']+")


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_ts(s: str | None) -> datetime | None:
    """SQLite datetime('now') strings are UTC 'YYYY-MM-DD HH:MM:SS'."""
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S") if s else None


def seconds_since(ts: str | None, now: datetime) -> int | None:
    t = parse_ts(ts)
    return max(0, int((now - t).total_seconds())) if t else None


def fast_answer(words: int, seconds: int | None) -> bool:
    return bool(seconds) and seconds > 0 and words >= 30 and words / seconds * 60 > MAX_WPM


def risk(counts: dict[str, int]) -> dict:
    points = sum(EVENT_WEIGHTS.get(k, 0) * v for k, v in counts.items())
    level = "high" if points >= 8 else "medium" if points >= 3 else "low"
    return {"points": points, "level": level, "counts": dict(counts)}


def effective(a: dict) -> int:
    """Proctor override wins over the automatic score."""
    return a["final_score"] if a.get("final_score") is not None else a["overall"]


def _jaccard(a: str, b: str) -> float:
    x, y = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    return len(x & y) / len(x | y) if x and y else 0.0


def similarity_alerts(items: list[dict], sim_fn, threshold: float = 0.9, min_words: int = 12) -> list[dict]:
    """Flag pairs of students whose answers to the same question are near-identical.

    items: dicts with question_id, question, user_id, name, answer.
    sim_fn(list[str], list[str]) -> matrix of cosine similarities (the app's embedder).
    """
    by_q: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        if len(it["answer"].split()) >= min_words:
            by_q[it["question_id"]].append(it)
    alerts = []
    for rows in by_q.values():
        if len(rows) < 2:
            continue
        m = sim_fn([r["answer"] for r in rows], [r["answer"] for r in rows])
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                if rows[i]["user_id"] == rows[j]["user_id"]:
                    continue
                s = max(float(m[i][j]), _jaccard(rows[i]["answer"], rows[j]["answer"]))
                if s >= threshold:
                    alerts.append({"question": rows[i]["question"], "a": rows[i]["name"], "b": rows[j]["name"],
                                   "a_id": rows[i]["user_id"], "b_id": rows[j]["user_id"], "similarity": round(s, 2)})
    return sorted(alerts, key=lambda x: -x["similarity"])


def group_alerts(alerts: list[dict]) -> list[dict]:
    """One row per student pair, with how many questions matched and the strongest similarity."""
    pairs: dict[tuple, dict] = {}
    for a in alerts:
        key = tuple(sorted((a["a_id"], a["b_id"])))
        g = pairs.setdefault(key, {"a": a["a"], "b": a["b"], "a_id": a["a_id"], "b_id": a["b_id"],
                                   "similarity": 0.0, "questions": []})
        g["similarity"] = max(g["similarity"], a["similarity"])
        g["questions"].append(a["question"])
    out = [{**g, "count": len(g["questions"])} for g in pairs.values()]
    return sorted(out, key=lambda g: (-g["count"], -g["similarity"]))


def histogram(scores: list[int], bins: int = 5) -> list[dict]:
    width = 100 // bins
    out = [{"label": f"{i * width}-{(i + 1) * width - (1 if i < bins - 1 else 0)}", "count": 0} for i in range(bins)]
    for s in scores:
        out[min(bins - 1, max(0, s) // width)]["count"] += 1
    return out


def live_summary(participants: list[dict], attempts: list[dict], events: list[dict], total_q: int,
                 questions: dict[str, str], now: datetime | None = None) -> dict:
    """Everything the live board needs from raw rows."""
    now = now or now_utc()
    att_by_user: dict[int, list[dict]] = defaultdict(list)
    for a in attempts:
        att_by_user[a["user_id"]].append(a)
    ev_by_user: dict[int, Counter] = defaultdict(Counter)
    camera_by_user: dict[int, str] = {}
    for e in events:
        ev_by_user[e["user_id"]][e["type"]] += 1
        if e["type"] in ("camera_on", "camera_off"):
            camera_by_user[e["user_id"]] = "on" if e["type"] == "camera_on" else "off"

    rows = []
    for p in participants:
        mine = att_by_user.get(p["user_id"], [])
        scores = [effective(a) for a in mine]
        idle = seconds_since(p["last_seen"], now)
        if p["finished_at"]:
            status = "submitted"
        elif idle is not None and idle > IDLE_AFTER:
            status = "idle"
        else:
            status = "active" if mine else "joined"
        rows.append({
            "user_id": p["user_id"], "name": p["name"], "username": p["username"], "reg_no": p["reg_no"],
            "section": p["section"], "program": p["program"], "answered": len(mine), "total": total_q,
            "average": round(sum(scores) / len(scores)) if scores else None, "status": status,
            "last_seen_sec": idle, "risk": risk(ev_by_user.get(p["user_id"], Counter())),
            "camera": camera_by_user.get(p["user_id"], "not_checked"),
            "seconds": sum(a["seconds"] or 0 for a in mine),
        })

    all_scores = [effective(a) for a in attempts]
    per_q: dict[str, list[int]] = defaultdict(list)
    for a in attempts:
        per_q[a["question_id"]].append(effective(a))
    qrows = [{"question_id": qid, "question": questions.get(qid, qid), "average": round(sum(v) / len(v)), "answered": len(v)}
             for qid, v in per_q.items()]
    return {
        "stats": {"joined": len(rows), "active": sum(r["status"] in ("active", "joined") for r in rows),
                  "idle": sum(r["status"] == "idle" for r in rows),
                  "submitted": sum(r["status"] == "submitted" for r in rows),
                  "average": round(sum(all_scores) / len(all_scores)) if all_scores else None,
                  "flagged": sum(r["risk"]["level"] != "low" for r in rows)},
        "participants": rows, "questions": sorted(qrows, key=lambda q: q["average"]),
        "histogram": histogram(all_scores),
    }
