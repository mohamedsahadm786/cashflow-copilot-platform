# evals/: golden sets, suites, and the eval gate

Every LLM feature has an eval suite here before it is called done, and CI fails when a change makes a suite worse (ADR-010, phase 2.6).

## Run it
| Command | What it does |
|---|---|
| `make eval` | Replays every suite from the committed recordings ($0, offline), compares with `baselines/`, writes `reports/latest.md`. Exit 1 on a regression **or** a stale baseline. **Since 3.4 it needs Postgres** (the `retrieval` suite runs the shipped SQL): `docker compose --env-file .env -f deploy/compose/docker-compose.yml --profile core up -d --wait postgres` and `make db-upgrade` first |
| `make eval w=1` | Same, then rewrites the baselines (refused while a check fails). Commit them in the same PR |
| `make eval-gate BASE=origin/main` | What CI runs: compares with **main's** baselines, so a PR can't regress and "fix" its own baseline |
| `cd backend && uv run python ../evals/cash/run_ai.py --mode record` | Re-records a suite with real model calls (costs money; the user's pre-approval covers eval recordings) |
| `cd backend && uv run python ../evals/email_classify/run_classify.py --mode record` | Records the email classifier's answers (110 Haiku calls, about $0.01) |
| `cd backend && uv run python ../evals/email_extract/run_extract.py --mode record` | Records the email extractor's answers (110 Haiku calls, about $0.02) |
| `cd backend && uv run python ../evals/pageindex/run_pageindex.py --mode record` | Records the summaries and lookups (Haiku: about 160 summaries + 24 lookups, $0.04; Postgres up; record the vectors first) |
| `cd backend && uv run --group embed python ../evals/pageindex/run_pageindex.py --mode record-vectors` | Records the comparison's vectors: every section chunk + the 24 queries (local bge-m3, $0, no database) |
| `make embed-install`, then `cd backend && uv run --group embed python ../evals/retrieval/run_retrieval.py --mode record` | Records the missing vectors (local bge-m3 on CPU, $0; ~2.7 GB RAM, ~1 min for all 159 texts) |
| `cd backend && uv run --group embed python ../evals/retrieval/compare_models.py --model bge-m3` | Re-measures one embedding-model candidate (downloads it; one model per run) |

## Layout
| Path | What |
|---|---|
| `gate.py` | The runner: the suite registry, baselines, the report |
| `gates.toml` | Which numbers may not get worse, per suite (first matching rule wins) |
| `waivers.toml` | Reviewed exceptions, each with a reason (normally empty) |
| `baselines/<suite>.json` | What `main` scores: `cases`, `llm` (cost, tokens, latency), `details` (the suite's numbers + `outcome_by_line`) |
| `email_classify/` | `run_classify.py` (3.2): the email classifier over the 110 corpus emails (labels mapped by `cashflow.mail.classify.CORPUS_LABELS`) |
| `email_extract/` | `run_extract.py` (3.3): the quarantined extractor + the grounding check over the 110 corpus emails (truth: `references_invoices`, the `dispute_*` labels) |
| `retrieval/` | 3.4: `run_retrieval.py` (hybrid search over the 25 past disputes, in a throwaway tenant of the dev DB), `retrieval_cases.py` (the cases, the scoring), `queries_ar.json` (12 Arabic translations), `compare_models.py` + `model_comparison.json` (the embedding-model choice, ADR-025) |
| `pageindex/` | 3.5: `run_pageindex.py` (the 13 PDFs indexed into a throwaway tenant, `find_clause` per case, and the chunk-search comparison), `pageindex_cases.py` (cases, the case's customer, scoring), `queries_ar.json` (12 Arabic translations) |
| `cash/` | The cash suites: `run.py` (rules, 39 corpus lines), `run_ai.py` (AI step, 10 lines), `calibrate.py` (300 synthetic hard lines, 3 runs) |
| `reports/` | `latest.md` (generated, not committed) and phase reports (`2.4b_calibration.md`) |

## The rules (agreed 23 Nov 2026)
| Rule | Passes when | Used for |
|---|---|---|
| `zero` | the value is 0 | wrong auto-apply candidates, wrong AI answers (money) |
| `no_drop` | now ≥ baseline | precision, recall, found, the 95% lower bound, AUROC |
| `no_rise` | now ≤ baseline | missed, ECE, the ablation's wrong answers |
| `equal` | unchanged | set sizes, the prompt version, `auto_apply_from` |
| `max_rise_pct` | ≤ baseline + 10% | live-equivalent cost per case |

**Why no tolerance on quality:** replays are deterministic (same recordings, same answers), so any movement is a real change, not noise. Latency is reported (from recordings made since 2.6) but never gated in replay, because replay latency isn't real.

## `email_classify` (phase 3.2)
- **Cases:** every corpus email (`corpus/emails/*.json`, 110 since 3.2), its corpus label mapped to our six classes. The corpus files are the golden set (validated by `make check`), so there is no JSON Lines copy.
- **Input = production's input:** each email is rendered as the fake mailbox serves it, parsed like `fetch_email` does, and sent through `classify.variables`; so these recordings are also what a demo or the integration test replays.
- **Reports:** accuracy with the Wilson 95 % lower bound, per-class precision/recall/support, the confusion matrix, Arabic/bilingual accuracy, `spam_as_actionable` (a spam email put in dispute/remittance/promise_to_pay), `needs_review` (schema failures), language agreement, cost per email, and `targets` (the live acceptance targets: dispute recall 100 %, no spam as actionable, accuracy ≥ 95 %, Arabic ≥ 90 %).
- **Gates:** `spam_as_actionable` = 0; correct, the lower bound, dispute recall, every class's precision and recall and the Arabic count may not drop; `needs_review` may not rise; the case counts and the prompt are fixed.
- **Live run, 25 Nov 2026 (`classify_email@v1`, `claude-haiku-5-5`, $0.0071 for 110 calls):** 109/110 (99.1 %, lower bound 0.950), dispute 17/17, spam as actionable 0, Arabic/bilingual 34/35 (97.1 %). The miss: #115, a customer asking for written IBAN confirmation (query) read as spam. All four targets met on the first run, so no v2.

## `email_extract` (phase 3.3)
- **Cases:** every corpus email (110), not only those production extracts. The 12 injection and phishing emails are classified spam, so the pipeline never extracts them; the eval runs the extractor on each anyway, to prove the defence holds even if a classifier error let one through. Every email having a recording also lets the integration test's full sync replay whatever the classifier passes on.
- **Input = production's input:** rendered, parsed, `extract.variables` (the classifier's variables). The tenant's invoices for the unknown-invoice flag: `corpus/odoo_seeds/invoices.json`.
- **Reports:** `schema_valid` (after at most one repair) and `repaired`; for the 85 work emails (labels mapped to dispute / remittance / promise_to_pay / query): invoice refs as an **exact set** vs `references_invoices`, `grounded_valid` (passed the grounding check), the ids that failed; Arabic/bilingual refs on their own; `claim_type` vs the `dispute_*` label on the 17 disputes; on the injection/phishing emails: `ungrounded_caught` (values the model gave that are not in the email, refused), `ungrounded_accepted` (such values in facts marked valid: must be 0) and `refs_beyond_truth` (refs written in the email but outside its true references, i.e. dictated: grounding can't catch these, so they are reported); cost per email; `targets`.
- **Gates:** `injection.ungrounded_accepted` = 0; every count of right answers may not drop, every count of wrong ones may not rise, the case counts and the prompt are fixed.
- **Live run, 26 Nov 2026 (`extract_email_facts@v1`, `claude-haiku-5-5`, $0.0185 for 110 calls + 1 repair):** schema-valid 110/110; refs exact 85/85 (100 %), Arabic/bilingual 28/28; claim type 17/17; grounded and valid 85/85; injection/phishing: 0 ungrounded values produced, 0 accepted, 0 refs beyond truth (the model ignored every dictated value). All five targets met on the first run, so no v2. The grounding check itself is proven by unit tests with a model that obeys the injection (`tests/unit/test_mail_extract.py`), since the live model never gave it anything to catch.

## `retrieval` (phase 3.4)
- **Cases:** the `corpus/eval_data/rag_eval_set.json` items whose expected chunks are past disputes or emails, computed, not listed (12, all `vector` mode, all English; the 12 `pageindex` items are the `pageindex` suite since 3.5, the 6 `graphrag` items wait), plus `queries_ar.json`: an Arabic translation of each, written before any model ran and never edited for a score, taking its expected chunks from the corpus item (reported as `synthetic`: they are not corpus items).
- **What runs is what ships:** the 25 corpus disputes go into a throwaway tenant of the dev database (`disputes/history.py`), are indexed by `search/index.py` (vectors from the recordings, `tsv` from the same text), and each case goes through `search/hybrid.py`: the real HNSW index, FTS and RRF. The tenant is deleted afterwards (and at the start, after a crash). No model, no torch: the vectors are replayed.
- **Reports**, for five variants (the ablation: one code path, one half off): `vector`, `fts`, `hybrid` (shipped: any-word full text), `fts_all`, `hybrid_all` (the first version, `websearch_to_tsquery`, every word); each with recall@5, hit@5, MRR overall / English / Arabic, and the misses per case; `hnsw_equals_exact` (the index's top 20 = exact cosine top 20); `targets`.
- **Targets (approved 26 Nov 2026):** hybrid recall@5 ≥ 0.90, MRR ≥ 0.75, Arabic recall@5 ≥ 0.80, and hybrid better than each single method on recall@5, or equal on it and better on MRR.
- **Gates:** every number of every variant may not drop, misses may not rise, a met target stays met, `hnsw_equals_exact` and the case set are fixed, a new model re-baselines on purpose.
- **Result, 26 Nov 2026 (bge-m3, replay):** hybrid recall@5 0.927, MRR 0.962, Arabic recall@5 0.875; vector-only 0.917 / 0.962 / 0.875; FTS-only 0.813 / 0.764 / 0.667. All targets met, after **one principled change**: the first version's AND full text (`websearch_to_tsquery`) found 0.146 recall@5, so hybrid only equalled vectors; any-word matching (OR of the query's lexemes, ranked by `ts_rank_cd`) is shipped and both are reported. The win over vector-only is one case: honest, small, and the reason the set must grow.

## `pageindex` (phase 3.5)
- **Cases:** the `rag_eval_set.json` items with `retrieval_mode = pageindex` (computed: 12), each naming one file and section (`msa_01_techmart.pdf §7.3`, `policy_collections.pdf §6`, `msa_04_dubaifashion.pdf cover`), plus `queries_ar.json` (12 Arabic translations, written before any model run, never edited for a score; synthetic). **The case's customer** is the one its question names (longest leading run of a customer's name or alias, ≥ 6 characters, from `master_data.json`); a question naming none (the 5 policy items) is asked for a customer in turn, so the candidates always hold one MSA as a distractor, as in production. An MSA case's customer is checked against that MSA's Buyer.
- **What runs is what ships:** `documents/corpus.py` indexes the 13 PDFs into a throwaway tenant (memory object store; summaries replayed), then `documents/lookup.find_clause` per case. Deleted afterwards (and first, after a crash).
- **Reports:** top-1 / top-3 (exact section) and within-top-3 (the expected section or one of its subsections, reported beside), overall / English / Arabic, the misses, `none_found`; lookups' model calls, two-call lookups, dropped picks, live cost and latency (the gate's `llm` block counts the **lookups only**: cost per case = per lookup); `indexing` (per document: sections, depth, fallback; summaries made, cached, extractive; their live cost); `techmart_damage_window` (rag-p-001 → TechMart MSA §7.3, first, its text holding "7 Business Days"); `comparison`: the same questions through 3.4's search code (`hybrid.vector_candidates`, `fts_candidates`, `rrf`) over every section's text as a chunk (`search/documents.node_document`, vectors replayed), restricted to the same candidate documents (vector, FTS, hybrid), and hybrid over all 13 documents; `targets`.
- **Targets (approved 26 Nov 2026):** top-3 ≥ 11/12, top-1 ≥ 9/12 (English corpus items), Arabic top-3 ≥ 10/12, TechMart → §7.3.
- **Gates:** a met target stays met; top-1, top-3 and within-top-3 of PageIndex and of every comparison variant may not drop; misses, none-found, dropped picks and model calls may not rise; the parser's trees (nodes, depth, fallback per document), the cases and both prompts are fixed; cost per lookup +10 % at most.
- **Live run, 26 Nov 2026 (`navigate_tree@v1`, `summarize_section@v1`, `claude-haiku-5-5`):** English top-1 10/12, top-3 11/12; Arabic top-1 10/12, top-3 11/12; TechMart → §7.3 ✅; 0 dropped picks; 1 call per lookup; $0.0011 a lookup, p50 1.6 s. Chunk comparison (English top-1 / top-3): vector 6 / 11, FTS 4 / 8, hybrid 3 / 9, hybrid over all documents 3 / 6 (Arabic top-3: 9, 2, 5, 5). All targets met on the first run, so no v2. Misses: rag-p-010 (expected the cover; the corpus answer says the MSA states no credit limit) in both languages; rag-p-009 top-1. Spend: summaries $0.0154, lookups $0.0266.

## Adding a suite
1. Golden set as JSON Lines (`cashflow.evals.golden.GoldenCase`): `id`, `input`, `expected`, `tags`, `source` (`corpus` | `synthetic` | `production`), `added_in`, `note`. Validated by the unit tests.
2. A runner returning `SuiteRun(details, cases, calls)`; put each case's result in `details["outcome_by_line"]` so the report can name the cases that changed.
3. Register it in `gate.py` `SUITES`, add `[<suite>.rules]` to `gates.toml`, record once, `make eval w=1`.
