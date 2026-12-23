"""Zero-shot labelling, NER / term highlighting, keyword extraction and the communication score."""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_engine import CORPUS, FakeNli, GOOD, QS, create_app, make_scorer  # noqa: E402

from backend.engine import ModelHub  # noqa: E402
from backend.engine.backends import TfidfEmbedder  # noqa: E402
from backend.engine.delivery import MIN_WORDS, score_delivery  # noqa: E402
from backend.engine.keypoints import keypoints_for, split_sentences  # noqa: E402
from backend.engine.keywords import enrich_concepts, extract_keywords, mmr_rank, rake  # noqa: E402
from backend.engine.terms import highlight_terms  # noqa: E402
from backend.engine.zeroshot import ZeroShotLabeller  # noqa: E402

CONFIDENT = ("A transaction is a unit of work that either fully completes or has no effect at all. The database guarantees this "
             "through atomicity, consistency, isolation and durability. For example, a bank transfer debits and credits together.")
HESITANT = ("so um i think maybe a transaction is like, you know, kind of a thing that the the database does and i dont really "
            "know the rest, probably it should of been atomic or something")
Q = QS[0]


class DeliveryTests(unittest.TestCase):
    def test_confident_beats_hesitant(self):
        c, h = score_delivery(CONFIDENT), score_delivery(HESITANT)
        self.assertGreaterEqual(c["score"], 85); self.assertLessEqual(h["score"], 50)
        self.assertEqual(c["counts"], {"hedge": 0, "filler": 0, "grammar": 0})
        self.assertGreaterEqual(h["counts"]["hedge"], 4); self.assertGreaterEqual(h["counts"]["filler"], 2)
        self.assertEqual(c["label"], "Confident and fluent"); self.assertIn(h["label"], ("Very hesitant", "Somewhat hesitant"))
        self.assertTrue(h["tips"]); self.assertFalse(c["tips"])

    def test_short_answers_are_not_scored(self):
        r = score_delivery("Too short to judge here.")
        self.assertIsNone(r["score"]); self.assertIn(str(MIN_WORDS), r["note"])

    def test_flag_offsets_match_the_text(self):
        for text in (HESITANT, CONFIDENT, "The cache works, like, really well, and I think it is fine, you know, for most real workloads today."):
            for f in score_delivery(text)["flags"]:
                self.assertEqual(text[f["start"]:f["end"]].strip().lower(), f["text"].strip().lower(), f)

    def test_grammar_rules(self):
        kinds = {f["text"].lower() for f in score_delivery(HESITANT)["flags"] if f["kind"] == "grammar"}
        self.assertTrue({"the the", "should of", "dont"} <= kinds)
        self.assertEqual(score_delivery("The server had had a fault earlier today, so the whole team restarted every single service manually.")["counts"]["grammar"], 0)

    def test_no_false_alarms_on_normal_technical_text(self):
        for text in ("The U.S. server uses TCP and handles requests like HTTP does, with sockets, ports and many other layered protocols.",
                     "A stack works like a pile of plates, so the last element pushed is the first one popped, which suits undo features well."):
            self.assertEqual(score_delivery(text)["counts"], {"hedge": 0, "filler": 0, "grammar": 0}, text)

    def test_more_hedging_means_lower_confidence_part(self):
        base = "The index speeds up reads because the database can jump to rows directly instead of scanning every row in the table."
        hedgy = "I think maybe the index probably speeds up reads because the database could be jumping to rows instead of scanning every row."
        self.assertGreater(score_delivery(base)["parts"]["confidence"], score_delivery(hedgy)["parts"]["confidence"])

    def test_well_is_only_a_filler_at_the_start_of_a_sentence(self):
        self.assertEqual(score_delivery("The cache keeps hot rows in memory, which suits read heavy workloads and scales well in practice today.")["counts"]["filler"], 0)
        self.assertEqual(score_delivery("Well, the cache keeps hot rows in memory, which suits read heavy workloads and scales nicely in practice today.")["counts"]["filler"], 1)

    def test_weak_opening_is_penalised(self):
        direct = score_delivery("An index is a sorted structure that lets the database find rows quickly without scanning the whole table each time.")
        weak = score_delivery("Um so basically an index is a sorted structure that lets the database find rows quickly without scanning the whole table.")
        self.assertEqual(direct["parts"]["directness"], 100); self.assertLess(weak["parts"]["directness"], 100)


class FakeDoc:
    def __init__(self, text):
        i = text.index("Guido van Rossum"); j = text.index("garbage collector")
        self.ents = [mock.Mock(label_="PERSON", start_char=i, end_char=i + 16, text="Guido van Rossum"),
                     mock.Mock(label_="CARDINAL", start_char=0, end_char=3, text="One")]
        chunk = mock.Mock(start_char=j, text="garbage collector")
        w1 = mock.Mock(idx=j, text="garbage", is_stop=False, is_alpha=True); w2 = mock.Mock(idx=j + 8, text="collector", is_stop=False, is_alpha=True)
        chunk.__iter__ = lambda self_: iter([w1, w2])
        self.noun_chunks = [chunk]


class TermTests(unittest.TestCase):
    def test_rule_based_spans(self):
        ans = "In CPython the hashCode of a tuple helps HashMap style lookups, like my_dict.get() and ACID in PostgreSQL. OK, I agree."
        r = highlight_terms(ans, Q, nlp=None)
        got = {(s["kind"], s["text"]) for s in r["spans"]}
        for want in (("term", "CPython"), ("term", "hashCode"), ("term", "HashMap"), ("term", "my_dict.get()"), ("entity", "ACID"), ("term", "PostgreSQL")):
            self.assertIn(want, got)
        self.assertFalse({"OK", "I"} & {s["text"] for s in r["spans"]})

    def test_expected_terms_found_and_missing(self):
        r = highlight_terms("Lists are mutable but tuples are immutable.", Q)
        self.assertIn("mutable", r["expected_found"]); self.assertIn("immutable", r["expected_found"])
        self.assertTrue(r["expected_missing"])
        self.assertTrue(all(s["kind"] == "expected" for s in r["spans"] if s["text"].lower() in ("mutable", "immutable")))

    def test_spans_never_overlap_and_match_text(self):
        ans = "Lists are mutable; a tuple is immutable, so HashMap-like dictionary key lookups with ACID rules and my_var work."
        r = highlight_terms(ans, Q)
        last = 0
        for s in r["spans"]:
            self.assertGreaterEqual(s["start"], last); self.assertEqual(ans[s["start"]:s["end"]], s["text"]); last = s["end"]

    def test_spacy_branch_with_a_stand_in_model(self):
        ans = "One day Guido van Rossum designed the Python garbage collector carefully."
        r = highlight_terms(ans, Q, nlp=lambda text: FakeDoc(text))
        self.assertEqual(r["engine"], "spaCy NER + noun chunks")
        self.assertIn("Guido van Rossum", r["entities"]); self.assertNotIn("One", r["entities"])  # CARDINAL is not kept
        self.assertIn("garbage collector", r["terms"])

    def test_a_crashing_nlp_falls_back_to_rules(self):
        def boom(text): raise RuntimeError("model broke")
        r = highlight_terms("The ACID rules matter.", Q, nlp=boom)
        self.assertEqual(r["engine"], "rule-based"); self.assertIn("ACID", r["entities"])


class KeywordTests(unittest.TestCase):
    TEXT = ("Photosynthesis is the process by which plants convert light energy into chemical energy stored in glucose. "
            "It takes place in the chloroplasts and needs water and carbon dioxide.")

    def test_rake_finds_content_phrases_without_stopwords(self):
        phrases = [p for p, _ in rake(self.TEXT, top=10)]
        self.assertIn("carbon dioxide", phrases); self.assertIn("glucose", phrases)
        self.assertTrue(all(w not in ("the", "and", "is", "by", "in") for p in phrases for w in p.split()))
        scores = [s for _, s in rake(self.TEXT, top=10)]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_extract_with_and_without_embedder(self):
        plain = extract_keywords(self.TEXT, None, top=4)
        self.assertEqual(plain[0]["method"], "RAKE"); self.assertLessEqual(len(plain), 4)
        ranked = extract_keywords(self.TEXT, TfidfEmbedder(CORPUS + [self.TEXT]), top=4)
        self.assertEqual(ranked[0]["method"], "RAKE + KeyBERT-style MMR")
        self.assertEqual(len({k["phrase"] for k in ranked}), len(ranked)); self.assertTrue(all(0 <= k["score"] <= 1 for k in ranked))

    def test_mmr_avoids_near_duplicates(self):
        class Emb:  # "a" and "a2" are identical, "b" is different
            def sim(self, doc, cands): return [0.9, 0.9, 0.5]
            def sim_matrix(self, r, c): return [[1, 1, 0], [1, 1, 0], [0, 0, 1]]
        order = [p for p, _ in mmr_rank("doc", ["a", "a2", "b"], Emb(), top=2)]
        self.assertEqual(order, ["a", "b"])

    def test_enrich_builds_key_points_with_keywords_and_keeps_given_ones(self):
        built = enrich_concepts(self.TEXT, [], TfidfEmbedder(CORPUS))
        self.assertGreaterEqual(len(built), 2); self.assertTrue(all(c["keywords"] for c in built))
        kept = enrich_concepts(self.TEXT, [{"name": "Light", "description": "Plants use light energy", "keywords": ["light"]},
                                           {"name": "Gas", "description": "It needs carbon dioxide and water", "keywords": []}])
        self.assertEqual(kept[0]["keywords"], ["light"]); self.assertTrue(kept[1]["keywords"])


class FakeNliLabels:
    name = "fake-nli"
    def probs(self, pairs):  # entails when the label text shares a word with the sentence
        out = []
        for sent, hyp in pairs:
            hit = any(w in sent.lower() for w in hyp.lower().replace("this sentence is about", "").replace(".", "").split() if len(w) > 4)
            out.append({"entail": 0.9 if hit else 0.05, "neutral": 0.05, "contra": 0.05})
        return out


class FakeBart:
    name = "fake-bart"
    def scores(self, sentence, labels):
        i = 0 if "mutable" in sentence.lower() else len(labels) - 1
        return [0.9 if j == i else 0.1 / max(1, len(labels) - 1) for j in range(len(labels))]


class ZeroShotTests(unittest.TestCase):
    def setUp(self):
        self.kps = keypoints_for(Q)
        self.sents = split_sentences("Lists are mutable so you can change elements in place. Tuples are immutable and cannot be modified. "
                                     "Tuples can be used as dictionary keys because they are hashable. I like pizza on fridays.")

    def test_embedding_backend_labels_and_rejects_off_topic(self):
        r = ZeroShotLabeller(ModelHub(TfidfEmbedder(CORPUS))).label(self.sents, self.kps)
        self.assertIn("embedding similarity", r["method"])
        self.assertEqual(len(r["items"]), 4); self.assertIsNone(r["items"][-1]["label"])
        self.assertEqual(r["items"][0]["label"], self.kps[0].name); self.assertGreater(r["coverage"], 0)

    def test_nli_backend_is_used_when_available(self):
        hub = ModelHub(TfidfEmbedder(CORPUS), nli=FakeNliLabels())
        r = ZeroShotLabeller(hub).label(self.sents, self.kps)
        self.assertIn("NLI", r["method"]); self.assertTrue(all(0 <= it["score"] <= 1 for it in r["items"]))

    def test_bart_backend_takes_priority(self):
        hub = ModelHub(TfidfEmbedder(CORPUS), nli=FakeNliLabels())
        r = ZeroShotLabeller(hub, bart=FakeBart()).label(self.sents, self.kps)
        self.assertIn("fake-bart", r["method"]); self.assertEqual(r["items"][0]["label"], self.kps[0].name)

    def test_edge_cases(self):
        z = ZeroShotLabeller(ModelHub(TfidfEmbedder(CORPUS)))
        self.assertEqual(z.label([], self.kps)["items"], []); self.assertEqual(z.label(self.sents, [])["method"], "none")
        self.assertEqual(len(z.label(["Tuples are immutable and cannot change."] * 30, self.kps)["items"]), 12)


class IntegrationTests(unittest.TestCase):
    def test_result_carries_the_new_views(self):
        r = make_scorer().evaluate(GOOD, make_scorer().bank["py-list-tuple"])
        self.assertIn("score", r["delivery"]); self.assertIn("spans", r["highlights"]); self.assertIn("items", r["sentence_map"])

    def test_a_failing_extra_never_changes_or_breaks_the_score(self):
        s = make_scorer(); q = s.bank["py-list-tuple"]
        before = s.evaluate(GOOD, q)["overall"]
        with mock.patch("engine.scorer.score_delivery", side_effect=RuntimeError("boom")), \
             mock.patch("engine.scorer.highlight_terms", side_effect=ValueError("boom")):
            r = s.evaluate(GOOD, q)
        self.assertEqual(r["overall"], before); self.assertIsNone(r["delivery"]); self.assertIsNone(r["highlights"])


class BankKeywordApiTests(unittest.TestCase):
    PW = "correct-horse-1"
    REF = "DNS translates human readable domain names into IP addresses so that browsers can find servers. It works as a distributed hierarchical database of name servers."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(make_scorer(nli=FakeNli()), db_path=os.path.join(self.tmp.name, "t.db"))
        self.prof, self.stu = self.app.test_client(), self.app.test_client()
        self.prof.post("/api/auth/register", json={"username": "prof", "password": self.PW, "name": "Prof P", "role": "proctor", "proctor_code": "proctor123"})
        self.stu.post("/api/auth/register", json={"username": "asha", "password": self.PW, "name": "Asha K", "role": "student", "reg_no": "1234567", "section": "K1"})

    def tearDown(self): self.tmp.cleanup()

    def test_suggestions_endpoint(self):
        r = self.prof.post("/api/bank/keywords", json={"reference": self.REF})
        self.assertEqual(r.status_code, 200); d = r.get_json()
        self.assertTrue(d["keywords"]); self.assertTrue(d["concepts"]); self.assertTrue(all(c["keywords"] for c in d["concepts"]))
        self.assertEqual(self.prof.post("/api/bank/keywords", json={"reference": "too short"}).status_code, 400)
        self.assertEqual(self.stu.post("/api/bank/keywords", json={"reference": self.REF}).status_code, 403)
        self.assertEqual(self.app.test_client().post("/api/bank/keywords", json={"reference": self.REF}).status_code, 401)

    def test_saved_questions_get_key_points_and_keywords_automatically(self):
        r = self.prof.post("/api/bank", json={"question": "What does DNS do for a browser?", "reference": self.REF}).get_json()
        self.assertGreaterEqual(len(r["concepts"]), 2); self.assertTrue(all(c["keywords"] for c in r["concepts"]))
        own = self.prof.post("/api/bank", json={"question": "What does DNS do again?", "reference": self.REF,
                                                "concepts": [{"name": "Lookup", "description": "Names become addresses", "keywords": ["lookup"]}]}).get_json()
        self.assertEqual(own["concepts"][0]["keywords"], ["lookup"])

    def test_generated_drafts_include_keywords(self):
        notes = ("Photosynthesis\nPhotosynthesis is the process by which plants convert light energy into chemical energy stored in glucose. "
                 "It takes place in the chloroplasts and needs water and carbon dioxide.\n\nCellular respiration\nCellular respiration releases energy from glucose "
                 "in the mitochondria. It uses oxygen and produces carbon dioxide, water and ATP.")
        d = self.prof.post("/api/bank/generate", json={"notes": notes, "count": 2}).get_json()
        self.assertTrue(d["drafts"]); self.assertTrue(all(c["keywords"] for dr in d["drafts"] for c in dr["concepts"]))


if __name__ == "__main__":
    unittest.main()
