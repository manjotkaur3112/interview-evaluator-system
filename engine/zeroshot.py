"""Zero-shot classification: which key point does each sentence of the answer talk about?

"Zero-shot" means the labels (here: the key points of the current question) were never seen during
training. The model is given a sentence and a label and decides whether the sentence is about it, by
turning the label into a natural-language hypothesis ("This sentence is about <label>.") and asking an
NLI model whether the sentence entails it. This is the method behind the facebook/bart-large-mnli
zero-shot pipeline.

Three interchangeable back ends, best available first:
  1. BART-MNLI   opt-in with ZEROSHOT_MODEL=facebook/bart-large-mnli (needs `transformers`, ~1.6 GB)
  2. NLI hub     the small NLI cross-encoder the scorer already loads, run on the 2 best candidate labels
  3. embeddings  cosine similarity between the sentence and each label (works with the TF-IDF fallback)
"""
from __future__ import annotations

import os

import numpy as np

from .text import shorten

TEMPLATE = "This sentence is about {}."
MAX_SENTENCES = 12


class BartZeroShot:
    """Hugging Face zero-shot pipeline (optional, heavy)."""

    def __init__(self, model_name: str):
        from transformers import pipeline

        self.name = model_name
        self.pipe = pipeline("zero-shot-classification", model=model_name)

    def scores(self, sentence: str, labels: list[str]) -> list[float]:
        out = self.pipe(sentence, candidate_labels=labels, hypothesis_template=TEMPLATE, multi_label=False)
        by_label = dict(zip(out["labels"], out["scores"]))
        return [float(by_label[label]) for label in labels]


class ZeroShotLabeller:
    def __init__(self, hub, bart=None):
        self.hub = hub
        self._bart = bart
        self._bart_tried = bart is not None

    def _backend_bart(self):
        if not self._bart_tried:
            self._bart_tried = True
            name = os.getenv("ZEROSHOT_MODEL")
            if name:
                try:
                    self._bart = BartZeroShot(name)
                except Exception as exc:
                    print(f"[zeroshot] {name} unavailable ({type(exc).__name__}); using the NLI/embedding back end")
        return self._bart

    def label(self, sentences: list[str], keypoints: list, threshold: float | None = None) -> dict:
        """Assign each sentence to its best key point, or None when it matches none.

        keypoints: objects with .name and .text (KeyPoint) or dicts with those keys.
        Returns {"method", "items": [{sentence, label, score, runner_up}], "coverage"}.
        """
        names = [k.name if hasattr(k, "name") else k["name"] for k in keypoints]
        texts = [k.text if hasattr(k, "text") else k.get("text", k["name"]) for k in keypoints]
        # a truncated name ("Lists are mutable, so you can add, remove or...") makes a poor hypothesis: use the full text
        hyp = [t if n.endswith("…") else n for n, t in zip(names, texts)]
        sentences = sentences[:MAX_SENTENCES]
        if not sentences or not names:
            return {"method": "none", "items": [], "coverage": 0.0}

        emb = self.hub.embedder
        sims = np.asarray(emb.sim_matrix(sentences, [f"{n}. {t}" for n, t in zip(names, texts)]), dtype=float)  # (sentences, labels)
        bart, nli = self._backend_bart(), self.hub.nli

        if bart is not None:
            method, floor = f"zero-shot {bart.name}", 0.5
            probs = np.array([bart.scores(s, hyp) for s in sentences])
        elif nli is not None:
            method, floor = f"zero-shot NLI ({nli.name}) on the 2 closest labels", 0.5
            probs = np.zeros_like(sims)
            pairs, where = [], []
            for i in range(len(sentences)):
                for j in np.argsort(-sims[i])[:2]:
                    pairs.append((sentences[i], TEMPLATE.format(hyp[j])))
                    where.append((i, int(j)))
            for (i, j), p in zip(where, nli.probs(pairs)):
                probs[i, j] = p["entail"]
        else:
            method = f"embedding similarity ({emb.name})"
            floor = threshold if threshold is not None else float(getattr(emb, "partial_sim", 0.4))
            probs = sims

        items = []
        for i, sent in enumerate(sentences):
            order = np.argsort(-probs[i])
            best = int(order[0])
            score = float(probs[i, best])
            hit = score >= (threshold if threshold is not None else floor)
            runner = int(order[1]) if len(order) > 1 and probs[i, int(order[1])] >= (threshold if threshold is not None else floor) else None
            items.append({"sentence": shorten(sent, 200), "label": names[best] if hit else None, "score": round(score, 2),
                          "runner_up": names[runner] if runner is not None and hit else None})
        covered = {it["label"] for it in items if it["label"]}
        return {"method": method, "items": items, "coverage": round(len(covered) / len(names), 2)}
