"""Question-paper import, long files and JSON error responses (a real bug: a 104 KB file gave an HTML 413)."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_engine import FakeNli, create_app, make_scorer  # noqa: E402

from backend.engine.qgen import MAX_PAPER_QUESTIONS, draft_questions, parse_question_paper  # noqa: E402

LONG_Q = ("An organisation is developing an AI-based content platform. It wants to produce product descriptions from specifications, "
          "summarise customer conversations, and answer questions based on conversation history. During testing, some API requests exceed "
          "the model's context limit and responses sometimes vary between repeated API requests. Examine how Generative AI and LLMs can "
          "support the requirements. Discuss the role of tokens, context window and temperature, and recommend design strategies.")
PAPER = f"""Unit I – Introduction to Generative AI and Large Language Models
Part A – Subjective Questions (10 Marks Each)
1. {LONG_Q} [CO1, 10 Marks]
2. A startup is evaluating transformer based models for a customer support chatbot. The team must decide between a decoder-only and an
encoder-decoder architecture. Compare both architectures, explain self-attention and justify your choice.
3. Explain the difference between pre-training and fine-tuning in large language models. (10 marks)

Unit II – Prompt Engineering
Part B – Short Questions
1. What is a token?
2. How does temperature change the output of a language model?
"""
QA_PAPER = """Unit I – Basics
1. Explain what a token is in a language model and why the context window matters.
Answer: A token is the basic unit of text a model reads, usually a word or part of a word.
The context window is the maximum number of tokens it can handle in one request.
1. Tokens are counted for both prompt and reply.
2. Text beyond the window is ignored, so long chats must be summarised.
2. Explain how temperature changes the output of a model?
Ans: A low temperature gives focused and repeatable answers while a high temperature gives varied and creative answers.
3. Describe what an embedding is.
"""
NOTES_LIST = "Facts to remember\n1. Lists are mutable sequences.\n2. Tuples are immutable sequences.\n3. Sets hold unique values only.\n"


class PaperParserTests(unittest.TestCase):
    def test_parses_numbered_questions_with_units_and_continuation_lines(self):
        qs = parse_question_paper(PAPER)
        self.assertEqual(len(qs), 5)
        self.assertEqual([q["unit"] for q in qs], ["Unit I"] * 3 + ["Unit II"] * 2)
        self.assertGreater(len(qs[0]["text"]), 400)                       # the whole scenario is kept
        self.assertTrue(qs[0]["text"].endswith("design strategies."))      # task sentence not cut off
        self.assertIn("encoder-decoder architecture", qs[1]["text"])       # joined across two lines
        self.assertNotIn("Marks", qs[0]["text"]); self.assertNotIn("marks", qs[2]["text"])  # tags removed

    def test_ordinary_notes_are_not_mistaken_for_a_paper(self):
        self.assertIsNone(parse_question_paper(NOTES_LIST))
        self.assertIsNone(parse_question_paper("Photosynthesis\nPlants convert light energy into chemical energy stored in glucose."))
        self.assertIsNone(parse_question_paper("1. What is a token?"))   # a single item is not a paper

    def test_numbering_styles_and_duplicates(self):
        txt = "Q1. Explain hashing in detail.\nQ2) Describe what a stack is.\n3) Explain hashing in detail.\n"
        qs = parse_question_paper(txt)
        self.assertEqual(len(qs), 2)

    def test_paper_drafts_have_no_reference_and_difficulty_by_length(self):
        out = draft_questions(PAPER, 5)
        self.assertEqual((out["mode"], out["engine"]), ("paper", "question paper import"))
        self.assertTrue(all(d["reference"] == "" and d["concepts"] == [] for d in out["drafts"]))
        self.assertEqual(out["drafts"][0]["difficulty"], "Hard"); self.assertEqual(out["drafts"][3]["difficulty"], "Easy")

    def test_paper_never_goes_to_the_llm(self):
        class Judge:
            name = "x"
            def generate_questions(self, *a): raise AssertionError("must not be called for a question paper")
        self.assertEqual(draft_questions(PAPER, 5, Judge())["mode"], "paper")

    def test_the_number_of_imported_questions_is_capped(self):
        many = "\n".join(f"{i}. Explain concept number {i} of transformers and why it matters in practice." for i in range(1, 200))
        self.assertEqual(len(parse_question_paper(many)), MAX_PAPER_QUESTIONS)


class PaperAnswerTests(unittest.TestCase):
    def test_answer_lines_become_reference_answers(self):
        qs = parse_question_paper(QA_PAPER)
        self.assertEqual(len(qs), 3)
        self.assertNotIn("Answer", qs[0]["text"]); self.assertNotIn("A token", qs[0]["text"])
        self.assertIn("context window is the maximum number of tokens", qs[0]["answer"])
        self.assertIn("focused and repeatable", qs[1]["answer"]); self.assertEqual(qs[2]["answer"], "")

    def test_numbered_points_inside_an_answer_stay_in_the_answer(self):
        qs = parse_question_paper(QA_PAPER)
        self.assertIn("Tokens are counted for both prompt and reply", qs[0]["answer"])
        self.assertIn("long chats must be summarised", qs[0]["answer"])

    def test_drafts_only_keep_answers_that_are_long_enough(self):
        d = draft_questions(QA_PAPER, 5)["drafts"]
        self.assertGreaterEqual(len(d[0]["reference"].split()), 8); self.assertEqual(d[2]["reference"], "")
        self.assertGreaterEqual(len(d[1]["reference"].split()), 8)

    def test_question_colon_numbering(self):
        qs = parse_question_paper("Question 1: Explain hashing in detail.\nQuestion 2: Describe what a stack is.\n")
        self.assertEqual(len(qs), 2)


class PaperApiTests(unittest.TestCase):
    PW = "correct-horse-1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(make_scorer(nli=FakeNli()), db_path=os.path.join(self.tmp.name, "t.db"))
        self.c = self.app.test_client()
        self.c.post("/api/auth/register", json={"username": "prof", "password": self.PW, "name": "Prof P", "role": "proctor", "proctor_code": "proctor123"})

    def tearDown(self): self.tmp.cleanup()

    def test_paper_via_the_endpoint_and_saving_after_adding_a_reference(self):
        d = self.c.post("/api/bank/generate", json={"notes": PAPER}).get_json()
        self.assertEqual(d["mode"], "paper"); self.assertEqual(len(d["drafts"]), 5)
        draft = d["drafts"][0]
        self.assertGreater(len(draft["question"]), 300); self.assertEqual(draft["category"], "Unit I")
        r = self.c.post("/api/bank", json=draft)
        self.assertEqual(r.status_code, 400); self.assertIn("reference", r.get_json()["error"])
        draft["reference"] = "Tokens are the units a model reads. The context window limits tokens per request. Temperature controls how random the output is."
        saved = self.c.post("/api/bank", json=draft)
        self.assertEqual(saved.status_code, 201); self.assertGreater(len(saved.get_json()["question"]), 300)
        self.assertTrue(saved.get_json()["concepts"])        # key points and keywords filled in on save

    def test_a_paper_with_answers_can_be_saved_straight_away(self):
        d = self.c.post("/api/bank/generate", json={"notes": QA_PAPER}).get_json()
        self.assertEqual((d["mode"], d["with_answers"]), ("paper", 2))
        self.assertEqual([self.c.post("/api/bank", json=x).status_code for x in d["drafts"]], [201, 201, 400])
        self.assertTrue(d["drafts"][0]["concepts"])      # key points and keywords were filled in

    def test_a_long_file_is_accepted_and_no_longer_returns_html(self):
        big = "\n".join(f"{i}. Explain concept number {i} of transformers in detail and why it matters." * 2 for i in range(1, 700))
        self.assertTrue(64 * 1024 < len(big) < 120_000, len(big))   # over the old 64 KB limit, under the notes limit
        r = self.c.post("/api/bank/generate", json={"notes": big})
        self.assertEqual(r.status_code, 200); self.assertEqual(r.get_json()["mode"], "paper")

    def test_too_large_requests_get_a_json_error(self):
        r = self.c.post("/api/bank/generate", json={"notes": "word " * 70000})  # 350 KB
        self.assertEqual(r.status_code, 413); self.assertEqual(r.mimetype, "application/json")
        self.assertIn("too large", r.get_json()["error"])

    def test_unknown_api_paths_return_json(self):
        r = self.c.get("/api/nope"); self.assertEqual((r.status_code, r.mimetype), (404, "application/json"))

    def test_notes_still_use_the_notes_mode(self):
        notes = ("Photosynthesis\nPhotosynthesis is the process by which plants convert light energy into chemical energy stored in glucose. "
                 "It takes place in the chloroplasts and needs water and carbon dioxide.\n\nCellular respiration\nCellular respiration releases "
                 "energy from glucose in the mitochondria. It uses oxygen and produces carbon dioxide, water and ATP.")
        self.assertEqual(self.c.post("/api/bank/generate", json={"notes": notes}).get_json()["mode"], "notes")


if __name__ == "__main__":
    unittest.main()
