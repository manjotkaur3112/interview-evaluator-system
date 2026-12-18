# Interview Answer Evaluator (CSB306 NLP-03, advanced build)

A Flask app that grades a written answer to a technical interview question with an ensemble
of NLP models and shows the evidence behind every score.

## Run

```bash
python -m venv venv
venv\Scripts\activate                     # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
python -m spacy download en_core_web_sm   # optional, better sentence splitting
python app.py                             # http://127.0.0.1:5000
```

The first run downloads three small models from Hugging Face (about 500 MB in total, internet
needed once). Any model that fails to load is skipped and the app keeps running; the chips at
the top of the page show what is active.

Optional Claude judge: `set ANTHROPIC_API_KEY=...` (macOS/Linux: `export`) before `python app.py`.

Live exam camera streaming requires HTTPS for non-localhost students. The app uses public STUN
servers by default; some school, mobile, and corporate networks also require a TURN relay. Set
`RTC_TURN_URLS` to one or more comma-separated TURN URLs and set `RTC_TURN_USERNAME` and
`RTC_TURN_CREDENTIAL` to the relay credentials before starting the app. Without a reachable TURN
relay, video may remain disconnected on restrictive networks even when camera permission is granted.

## Pipeline

| Stage | Technique | Model |
|---|---|---|
| Relevance | Bi-encoder cosine similarity, blended 50/50 with a cross-encoder | `all-MiniLM-L6-v2`, `cross-encoder/stsb-roberta-base` |
| Completeness | The reference is split into atomic key points. Each is matched against the answer's sentences (alignment), then verified by lexical hit or NLI entailment | `cross-encoder/nli-deberta-v3-small` |
| Correctness | NLI contradiction detection. An answer that says the opposite of a key point is flagged, and the overall score is capped at 70 | same NLI model |
| Terminology | Expected technical terms (curated, or spaCy noun chunks for custom questions) | spaCy |
| Clarity | Length fit, sentence length, fillers, repetition, connectors, reading grade | rules, textstat |
| LLM judge (optional) | Rubric grading, model answer and follow-up question; blended with the local score (`LLM_WEIGHT`, default 0.35). The answer is wrapped in tags with an injection guard | Claude via `anthropic` |

Weights: relevance 25, completeness 30, correctness 20, terminology 10, clarity 15. If a model
is missing, its dimension is dropped and the rest are renormalised. Without NLI, factual
correctness is not checked (the UI hides that bar).

## New in this version

| Feature | What it does |
|---|---|
| **Mock interview** | A timed round of 3-10 questions, ordered easy to hard and weighted toward weak topics and reviews that are due. You see one report at the end: readiness label, topic and skill breakdown, the points you missed most often, a study plan, and a print/PDF button |
| **Spaced repetition** | Every bank question gets an SM-2 style review date from your score. `Suggest next` serves due reviews first and a badge shows how many are due |
| **Confidence band** | Each score comes with a +/- band driven by model disagreement, borderline key points, very short answers, missing models and disagreement with the Claude judge |
| **Follow-up questions** | Works offline: the weakest key point becomes an interviewer-style follow-up you can answer and get graded on straight away |
| **Answer timing** | Seconds per answer are stored and shown in reports |
| **CSV export** | `/api/export.csv` (formula-injection safe) |
| **Ablation benchmark** | `python scripts/benchmark.py --ablation` compares TF-IDF, SBERT, +cross-encoder, +NLI, with bootstrap 95% intervals |
| **Docker + CI** | `Dockerfile` (gunicorn) and a GitHub Actions workflow that runs the tests without downloading models |

## Roles and live exams (student / proctor)

Sign up at `/login` as a **student** (name, registration number, section, program) or a **proctor** (needs the access code).

**Quick demo (recommended before presenting):**

```bash
export PROCTOR_CODE=proctor123          # sign-up code for proctors (change it before sharing the app)
python scripts/seed_demo.py              # 8 students, one live exam, a copied pair, a flagged student
python app.py                            # open http://127.0.0.1:5000/login
# proctor: demo_proctor / demo-pass-123      student: asha / demo-pass-123
```

| Role | What they can do |
|---|---|
| **Student** | Practice, mock interviews and review schedule saved to their account; **Join live exam** with a 6-character code; countdown timer enforced by the server; each student sees the questions in a different order; scores stay hidden until the proctor releases them |
| **Proctor** | Create an exam (topic, number of questions, time limit); **live board** that refreshes every 4 s with each student's name, reg. no., section, progress, running average, status (joined / active / idle / submitted) and integrity risk; click a student to read every answer, rubric scores and missed key points, then **override a score** with a note; close or reopen the exam; **insights** (score histogram, hardest questions, section averages, leaderboard); **similarity alerts** for near-identical answers; CSV export |

**Integrity signals** (logged and shown to the proctor, never used to block a student): tab switches, paste, copy, and answers typed faster than 250 words per minute. Pairs of students with near-identical answers are flagged using the same embedder as the scorer. These are hints for a human to review, not proof of cheating.

### Question bank, notes, voice, PDFs, live stream and camera

| Feature | How it works |
|---|---|
| **Question-bank editor** | Signed-in users (students and proctors) write their own questions with a reference answer and optional key points (auto-extracted if left empty). Questions are **private** unless shared; proctors can build an exam from "only my questions". A question used in an exam cannot be edited or deleted. API: `/api/bank` (GET, POST, PUT, DELETE) |
| **Questions from notes** | Paste or upload `.txt` / `.md` notes and review drafted questions before saving them. Works offline (headings and definitions become questions, sentences become key points). With `ANTHROPIC_API_KEY` set it asks Claude for better drafts and falls back to the offline method if that fails. Nothing is saved until you approve it. **A question paper** (numbered questions such as `1.`, `Q2)`, with `Unit` and `Part` headings) is detected and imported as it is, up to 40 questions, with the unit as topic. If a question is followed by an `Answer:` (or `Ans:`) line, that becomes its reference answer and the draft can be saved straight away; otherwise you add the reference answers yourself. Sample files are in `test_files/`. Files up to 200 KB and 120,000 characters are accepted |
| **Speak your answer** | Mic button on practice, mock interview and exam answers using the browser's speech recognition (Chrome, Edge, Safari). Audio is handled by the browser, not by this server |
| **PDF reports and certificates** | Proctor: class report (`/api/exams/<id>/report.pdf`). Student: certificate of achievement once the proctor has released results and the average reaches `CERT_PASS_MARK` (default 60). Every certificate has a verification code and a public page `/verify/<code>` that confirms it is genuine |
| **Live board stream** | The proctor board updates over **server-sent events** (`/api/exams/<id>/stream`), with automatic fallback to 4-second polling. SSE was chosen over WebSockets because the board only needs server-to-browser updates, it reconnects by itself, works through ordinary proxies and needs no extra dependency |
| **Camera check (optional per exam)** | The proctor ticks "Camera check" when creating the exam. Students must turn the camera on themselves. Frames are analysed **inside the browser only** (covered lens, and face count where the browser supports the FaceDetector API); video is never recorded or uploaded. The server receives only the labels `no_face`, `multi_face` and `camera_off`, which are shown as integrity flags and need two checks in a row to fire |

Each open proctor board holds one connection, so run with several threads (the Dockerfile uses `--threads 16`).

### More NLP in every result

Each evaluation now carries four extra views next to the score (they never change it, and a failure in one never breaks scoring):

| View | Concept | Notes |
|---|---|---|
| **Answer map** | Zero-shot classification | Labels each sentence with the key point it covers. Uses the NLI model already loaded; set `ZEROSHOT_MODEL=facebook/bart-large-mnli` (needs `transformers`) for BART-MNLI |
| **Terms and entities** | NER, noun chunks, term highlighting | spaCy NER when `en_core_web_sm` is installed (`python -m spacy download en_core_web_sm`), rule-based otherwise. Expected terms you missed are listed |
| **Delivery and confidence** | Hedging, filler and grammar analysis | Confidence, fluency, grammar and directness, with every flagged phrase highlighted and explained |
| **Auto keywords** | RAKE + KeyBERT-style MMR ranking | The question editor has a "Suggest key points and keywords" button; saving a question or generating drafts fills in any that are missing |

See **docs/NLP_CONCEPTS.md** for every NLP concept in the project, where it is in the code, a one-line viva answer and likely teacher questions.

**Security notes:** passwords are hashed (werkzeug), sessions are signed HttpOnly SameSite cookies, sign-in and sign-up are rate limited per IP, proctor sign-up needs `PROCTOR_CODE`, proctors can only open their own exams, and all APIs check the role on the server. Set `SECRET_KEY` and `COOKIE_SECURE=1` (behind HTTPS) in production.

| Variable | Purpose | Default |
|---|---|---|
| `PROCTOR_CODE` | code required to create a proctor account | `proctor123` |
| `SECRET_KEY` | cookie signing key | random, saved next to the database |
| `COOKIE_SECURE` | `1` to send cookies over HTTPS only | off |
| `DB_PATH` | SQLite file | `instance/attempts.db` |

Other features: reranking against all other questions (warns if you picked the wrong one),
evidence sentence for each key point, sentences that matched nothing, keyword-stuffing alert,
SQLite attempt history, per-topic and per-dimension analytics, adaptive "Suggest next"
(weakest topic first), voice answers (browser speech recognition, Chrome or Edge), custom
questions with auto-extracted key points, request rate limiting, light and dark theme.

## Settings (environment variables)

`FORCE_TFIDF=1` offline mode. `LIGHT_MODE=1` embeddings only (skip cross-encoder and NLI).
`SBERT_MODEL`, `CROSS_ENCODER_MODEL`, `NLI_MODEL` swap models (for example
`BAAI/bge-base-en-v1.5`). `ANTHROPIC_MODEL`, `LLM_WEIGHT`, `DISABLE_LLM=1`, `DB_PATH`, `PORT`.

## Layout

```
accounts.py            sign-up, sign-in, role guards (student / proctor)
exams.py               live exam rooms: create, join, answer, events, live board, overrides, export
engine/proctor.py      integrity risk, similarity alerts, live summary
scripts/seed_demo.py   demo class for presentations
static/, templates/    ui.css + common.js; auth, exam, proctor and practice pages
app.py                 app factory and API (evaluate, history, analytics, next, sessions, review, export)
db.py                  SQLite persistence, spaced-repetition state, sessions (auto-migrates old databases)
engine/srs.py          SM-2 style review scheduling
engine/planner.py      mock-interview planning and the session report
engine/followup.py     offline follow-up question generator
engine/backends.py     SBERT, TF-IDF fallback, cross-encoder, NLI, ModelHub
engine/keypoints.py    question loading, key-point and term extraction (spaCy)
engine/scorer.py       ensemble scoring, evidence, alerts, feedback
engine/clarity.py      clarity metrics
engine/llm.py          optional Claude judge
data/questions.json    14 questions with reference answers and key points
data/labeled_answers.csv   tiny seed set for the benchmark (replace with real labels)
scripts/benchmark.py   Pearson / Spearman / MAE against human scores
tests/                 python -m unittest discover -s tests -v
```

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/evaluate` | score one answer (`question_id` or `custom`, optional `seconds`) |
| `POST /api/session/start` | `{count, category}` -> session id and first question |
| `POST /api/session/<id>/answer` | score the current question, return the next one |
| `GET /api/session/<id>/report` | aggregated report and study plan |
| `GET /api/review/due` | questions whose spaced-repetition date has arrived |
| `POST /api/auth/register`, `/login`, `/logout`; `GET /api/auth/me` | accounts |
| `POST /api/exams`, `GET /api/exams/<id>/live`, `/results`, `/alerts`, `/student/<uid>`, `/export.csv`; `POST .../override`, `.../status` | proctor |
| `POST /api/exams/join`, `GET .../state`, `POST .../answer`, `.../event`, `.../finish`, `GET .../my-result` | student |
| `GET /api/next`, `/api/history`, `/api/analytics`, `/api/export.csv` | practice helpers and data export |

## Docker

```bash
docker build -t iae-pro .
docker run -p 5000:5000 -e PROCTOR_CODE=change-me -e SECRET_KEY=$(openssl rand -hex 32) \
  -v iae-models:/models -v iae-data:/app/instance iae-pro
```

## Evaluating your system (for the report)

Collect 40-60 real answers, have two people score them 0-100, save them in
`data/labeled_answers.csv`, then run `python scripts/benchmark.py`. Run `python scripts/benchmark.py --ablation` to compare
configurations (TF-IDF only, SBERT, SBERT + cross-encoder, + NLI) with bootstrap 95% intervals.
The seed file was written by the author, so its numbers are only a format demo.
