# NLP concepts used in this project

A guide for the viva. Every row says what the concept is, where it lives in the code, and a one-line answer
you can give. Items marked **(optional model)** use a downloaded model when installed and a lighter fallback
otherwise, so the app always runs.

## 1. Text preprocessing

| Concept | Where | One-line answer |
|---|---|---|
| Tokenization | `engine/text.py` `tokenize` | Splits text into lowercase word tokens with a regex, keeping `c++` and `c#` intact. |
| Stopword removal | `engine/text.py` `STOPWORDS` | Drops very common words (the, is, of) so matching focuses on content words. |
| Stemming | `engine/text.py` `stem` | A small suffix stripper, so "immutability" and "immutable" count as the same term. |
| Sentence segmentation | `engine/keypoints.py` `split_sentences` | spaCy's parser when installed (**optional model**), otherwise a punctuation regex. |
| Lexical phrase matching | `engine/text.py` `contains_phrase` | Finds a stemmed multi-word keyword inside the stemmed answer. |

## 2. Text representation and similarity

| Concept | Where | One-line answer |
|---|---|---|
| TF-IDF vectors | `engine/backends.py` `TfidfEmbedder` | Sparse vectors that weight words by how rare they are. This is the offline fallback. |
| Sentence embeddings (SBERT) | `engine/backends.py` `SbertEmbedder` | A Siamese BERT maps each sentence to a dense vector so similar meanings are close. **(optional model)** |
| Cosine similarity | `engine/backends.py` `sim_matrix` | The angle between two vectors, used as semantic similarity. |
| Semantic textual similarity | `engine/scorer.py` `_relevance` | Compares the whole answer with the reference answer. |
| Bi-encoder vs cross-encoder | `engine/backends.py` `CrossEncoderSim` | A bi-encoder embeds texts separately (fast). A cross-encoder reads the pair together (more accurate). We blend both 50/50. **(optional model)** |
| Threshold calibration | `engine/backends.py` `calibrate`, `covered_sim`, `partial_sim` | Raw cosine values differ per model, so each embedder has its own "covered" and "partial" cut-offs. |

## 3. Inference and fact checking

| Concept | Where | One-line answer |
|---|---|---|
| Natural Language Inference (NLI) | `engine/backends.py` `NliModel`, `engine/scorer.py` `_assess_keypoints` | Decides whether the answer entails, contradicts or is neutral to each expected key point. **(optional model)** |
| Contradiction detection | `engine/scorer.py` `_decide`, `CONTRADICTION_CAP` | A confident contradiction caps the score at 70, so a fluent but wrong answer cannot score high. |
| Key-point (concept) coverage | `engine/scorer.py` `_completeness` | Each key point is covered, paraphrased, partial or missing, using lexical, embedding and NLI evidence together. |
| Ensemble scoring | `engine/scorer.py` `BASE_WEIGHTS` | Relevance 25%, completeness 30%, correctness 20%, terminology 10%, clarity 15%, renormalised when a model is missing. |
| Off-topic detection | `engine/scorer.py` `_off_topic` | Warns if the answer is closer to a different question in the bank. |

## 4. Information extraction (new)

| Concept | Where | One-line answer |
|---|---|---|
| Named Entity Recognition | `engine/terms.py` | spaCy's statistical NER tags organisations, products, people and languages in the answer. Rule-based fallback finds acronyms, CamelCase and code tokens. **(optional model)** |
| Noun-chunk term extraction | `engine/terms.py`, `engine/keypoints.py` `salient_terms` | Noun phrases are treated as candidate technical terms. |
| Technical-term highlighting | `engine/terms.py` `highlight_terms` | Expected, entity and term spans are shown in colour, and unused expected terms are listed. |
| Keyword extraction: RAKE | `engine/keywords.py` `rake` | Splits text at stopwords and punctuation, then scores each phrase by word degree divided by frequency. |
| Keyword extraction: KeyBERT-style | `engine/keywords.py` `mmr_rank` | Ranks RAKE candidates by embedding similarity to the text, using Maximal Marginal Relevance to avoid near-duplicates. |
| Automatic key-point generation | `engine/keywords.py` `enrich_concepts` | If a proctor gives no key points or keywords, they are built from the reference answer. |

## 5. Classification (new)

| Concept | Where | One-line answer |
|---|---|---|
| Zero-shot classification | `engine/zeroshot.py` | Labels each answer sentence with the key point it discusses, with no training on those labels. |
| NLI-based zero-shot method | `engine/zeroshot.py` | Turns a label into the hypothesis "This sentence is about X" and asks an NLI model if the sentence entails it. |
| BART-MNLI back end | `engine/zeroshot.py` `BartZeroShot` | Set `ZEROSHOT_MODEL=facebook/bart-large-mnli` to use the standard Hugging Face zero-shot pipeline. **(optional model, large)** |
| Retrieve-then-verify | `engine/zeroshot.py` | Embeddings shortlist two candidate labels per sentence and the NLI model verifies them, which is much cheaper than checking all. |

## 6. Style and communication analysis (new)

| Concept | Where | One-line answer |
|---|---|---|
| Hedging detection | `engine/delivery.py` | Lexicon of uncertainty phrases ("I think", "maybe", "not sure") lowers the confidence part. |
| Disfluency / filler detection | `engine/delivery.py` | Finds "um", "you know", "basically" and context-dependent "like" and sentence-opening "well". |
| Rule-based grammar checking | `engine/delivery.py` `grammar_issues` | High-precision rules: lowercase "I", repeated words, "should of", missing apostrophes, run-on sentences. |
| Delivery score | `engine/delivery.py` `score_delivery` | Confidence 35%, fluency 25%, grammar 25%, directness 15%. Shown beside the score, never mixed into it. |
| Readability | `engine/clarity.py` | Flesch-Kincaid grade (with `textstat`), average sentence length and type-token ratio for repetition. |
| Discourse connectors | `engine/clarity.py` `CONNECTORS` | Counts words like "because" and "therefore" as a sign of structured reasoning. |

## 7. Generation and judging

| Concept | Where | One-line answer |
|---|---|---|
| Rule-based question generation | `engine/qgen.py` | Headings and definition sentences in notes become questions, reference answers and key points. |
| LLM-as-judge | `engine/llm.py` | Optional Claude rubric scoring blended with the local score. The student's text is wrapped and the model is told to ignore instructions inside it (prompt-injection guard). **(optional API)** |
| Follow-up question generation | `engine/followup.py` | The weakest key point becomes an interviewer-style follow-up. |
| Speech-to-text | `static/common.js`, `templates/index.html` | The browser's Web Speech API turns spoken answers into text. |

## 8. Integrity and evaluation

| Concept | Where | One-line answer |
|---|---|---|
| Plagiarism / near-duplicate detection | `engine/proctor.py` `similarity_alerts` | Embedding cosine plus word-set Jaccard between students' answers to the same question. |
| Correlation with human scores | `scripts/benchmark.py` | Pearson, Spearman and mean absolute error against human-labelled answers. |
| Bootstrap confidence intervals | `scripts/benchmark.py` `bootstrap_ci` | Resamples the labelled answers 1000 times to show how reliable the correlation is. |
| Ablation study | `scripts/benchmark.py --ablation` | Compares TF-IDF, SBERT, +cross-encoder, +NLI to show what each component adds. |
| Score confidence band | `engine/scorer.py` `_confidence` | A plus-or-minus band from model disagreement, borderline key points and answer length. |

## Questions a teacher may ask

1. **Why embeddings instead of keyword matching?** Students paraphrase. "Cannot be changed" and "immutable" share no words but share meaning. Keywords are still used as a fast, explainable extra signal.
2. **Why both a bi-encoder and a cross-encoder?** The bi-encoder is fast and gives vectors for every sentence. The cross-encoder is slower but more accurate on one pair, so it refines the relevance score.
3. **What does NLI add?** Similarity cannot tell "lists are immutable" from "lists are mutable": both are very close in meaning space. NLI detects the contradiction.
4. **What does zero-shot mean here?** The model was never trained on our key-point labels. We describe each label in words and the NLI model judges the match.
5. **How is RAKE different from KeyBERT?** RAKE is statistical and works from word co-occurrence only. KeyBERT ranks candidates with embeddings so the result reflects meaning. We use RAKE for candidates and embeddings to rank them.
6. **How do you know the score is good?** `scripts/benchmark.py` reports correlation with human scores and an ablation. The bundled data is a small seed set, so collect real labelled answers before quoting numbers.
7. **What if the models are not installed?** The app falls back to TF-IDF, rules and regexes and still scores answers, with a wider confidence band.
8. **Can the AI be fooled?** An answer that stuffs keywords can raise lexical matches, but the NLI contradiction check, the confidence band and similarity alerts reduce this. A real limit: any model can still be wrong, which is why proctors can override scores.
9. **Why is the delivery score separate?** It measures how an answer sounds, not whether it is right. Mixing them would let a confident wrong answer score well.
10. **Limits?** Rule-based grammar checks only catch common mistakes. Hedging and filler lexicons are English only. The offline fallback is weaker than the neural models. Face detection depends on the browser.

## Which parts need a model download

| Needs install | Used for | Without it |
|---|---|---|
| `sentence-transformers` | SBERT, cross-encoder, NLI | TF-IDF similarity, no NLI correctness check |
| `spacy` + `en_core_web_sm` | NER, noun chunks, better sentence splitting | Regex rules |
| `transformers` + `ZEROSHOT_MODEL` | BART-MNLI zero-shot | NLI or embedding zero-shot |
| `textstat` | Reading-grade metric | Metric hidden |
| `ANTHROPIC_API_KEY` | LLM judge, better question drafts | Local scoring and offline drafts |
