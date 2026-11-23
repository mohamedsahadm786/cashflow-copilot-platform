# Tracing (phase 2.5): one bank upload, followed across five processes

Written 23 Nov 2026, the HOW_TO_TEACH_ME way. **The values are fake and shortened** (a real trace id is 32 hex characters, a span id 16). The span names are the ones our code and Temporal's interceptor write; the live proof (`docs/proofs/2.5/`) shows the real ones.

**The question this answers:** an analyst uploads a statement and, 9 seconds later, an AI suggestion appears for one line. Something was slow (or failed). Which process, which step, which LLM call, and what did it cost? Logs say what *one* process did; a **trace** joins every process's work for that one upload into one tree.

---

## 1. The cast

| Name | Example value | What it is | Where it lives |
|---|---|---|---|
| Tenant | Rimalcrest, `t-7d3c`, tier `global` | The company uploading | `tenants` |
| Second tenant | Sahra, `t-91aa`, tier `uae_managed` | For the "what if" table | `tenants` |
| Bank line | `INV PAYMENT INV-2026-00l6`, AED 12,600 | A typo (`00l6`): the rules can't match it, so the AI step runs | `bank_lines` |
| Trace id | `4bf9…a1` | One id for the whole upload, in every span | each span |
| Span | `S1 … S9` (below) | One timed step: name, start, end, attributes, parent | sent to the OTLP endpoint |
| `traceparent` | `00-4bf9…a1-00f0…b7-01` | The trace id + the parent span id as one W3C string, so the next process can continue the trace | HTTP header, Temporal header, or the outbox payload's `_trace` |
| OTLP endpoint | `http://localhost:4318` | Where every process sends its spans (OTLP over HTTP) | `.env` `OTEL_EXPORTER_OTLP_ENDPOINT` |
| Jaeger | UI `http://localhost:16686` | Laptop viewer, keeps spans in memory | Compose profile `obs` (`make obs-up`) |
| Langfuse Cloud (EU) | `https://cloud.langfuse.com` | LLM dashboard; receives a **filtered copy** | SaaS; keys in `.env` |
| `LangfuseFilter` | — | Lets through only `chat` spans of `global` tenants | `observability/tracing.py` |
| `llm_usage.trace_id` | `4bf9…a1` | Links the cost row in our DB to the trace | `llm_usage` table |

---

## 2. The story, step by step

### Part 1: the upload request (process: `api`)
1. `POST /api/v1/bank-statements` arrives. `FastAPIInstrumentor` → **S1** `POST /api/v1/bank-statements`, a new trace `4bf9…a1`.
2. The file is parsed and stored. `SQLAlchemyInstrumentor` → one child span per SQL statement (**S2** `INSERT bank_lines`, …), parent S1.
3. `TemporalMatcher` starts the workflow. Temporal's `TracingInterceptor` → **S3** `StartWorkflow:BankStatementIngest`, and it puts the `traceparent` (`00-4bf9…a1-<S3 id>-01`) **into the workflow's Temporal headers**.

### Part 2: the workflows (process: `worker-workflows`)
4. The worker picks the workflow up and reads the header. → **S4** `RunWorkflow:BankStatementIngest`, parent S3: same trace, other process.
5. The rules run in one activity → **S5** `RunActivity:match_statement` (its SQL spans under it). The typo line ends in `review`.
6. One child workflow per waiting line → **S6** `RunWorkflow:CashApplication` (id `t-7d3c:line:…`).

### Part 3: the AI step (process: `worker-agents`)
7. `CashApplication` runs `ai_suggest` on the LLM queue → **S7** `RunActivity:ai_suggest`, on the agents worker.
8. The gateway opens one span per call: `INPUT: bank text → OPERATION: extract (quarantined, Haiku) → OUTPUT: checked facts`. → **S8** `chat claude-haiku-5-5`, `cashflow.llm.quarantined = true`.
9. `INPUT: facts + 3 candidate invoices → OPERATION: match_ambiguous v2 (Sonnet) → OUTPUT: INV-2026-0016, 0.45` → **S9** `chat claude-sonnet-5-5`.
10. At the end of each call, `genai.record_llm_call()` writes the **same facts as the `llm_usage` row** onto the span: model, tokens, cost, status, prompt version. **Never the prompt or the answer.** `llm_usage.trace_id` = `4bf9…a1`.

### Part 4: where the spans go
11. Each process batches its spans (`BatchSpanProcessor`) and sends them to `:4318/v1/traces` → Jaeger gets **S1–S9**.
12. A second processor, `LangfuseFilter`, looks at every finished span: `operation == chat` **and** `tier == global`? Only S8 and S9 pass → Langfuse Cloud EU.

### Part 5 (another day): the trace crosses the outbox
13. The analyst approves the proposal. `apply()` writes `ar.payment.applied` to the `outbox` **in the same transaction**, and `outbox.add_event()` adds `_trace = {"traceparent": "00-7c1e…02-…-01"}` to the payload.
14. Seconds later the `events` process claims the row. `bus._handle()` reads `_trace` and opens **`consume ar.payment.applied`** as a child of that trace (`tracing.continued()`).
15. The signaller sends `line_changed` to the line's workflow; the Temporal interceptor carries the trace on. One trace now shows: the approval click → the outbox → the consumer → the workflow waking up.

---

## 3. What's stored

**The outbox row (step 13), `outbox.payload`:**

| key | value |
|---|---|
| `bank_line_id` | `b-55e0…` |
| `invoice_number` | `INV-2026-0016` |
| `_trace` | `{"traceparent": "00-7c1e…02-1a2b…c3-01"}` |

**The `llm_usage` row (step 10):** `tenant_id t-7d3c · task reason · model claude-sonnet-5-5 · input_tokens 1,840 · output_tokens 96 · cost_usd 0.0070 · status ok · trace_id 4bf9…a1`

**Span S9 in Jaeger:** name `chat claude-sonnet-5-5` · `gen_ai.operation.name chat` · `gen_ai.request.model claude-sonnet-5-5` · `gen_ai.usage.input_tokens 1840` · `cashflow.tenant_id t-7d3c` · `cashflow.residency_tier global` · `cashflow.llm.prompt match_ambiguous@v2` · `cashflow.llm.cost_usd 0.007` · parent S7.

---

## 4. What if

| Something happens | Result | Why |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` is empty (tests, CI) | ✅ no tracer provider; spans are no-ops, nothing is sent | `enabled()` is false; `configure_tracing` returns None |
| Jaeger is stopped while the API runs | ✅ the upload still works; spans are dropped after the exporter's retries | Export runs in a background batch thread, never in the request |
| Sahra (`uae_managed`) gets an AI suggestion | ✅ S8/S9 go to Jaeger (our own endpoint), **not** to Langfuse | `LangfuseFilter.wanted()` needs `tier == global` |
| Someone adds the prompt text to a span | ❌ invoice numbers, payers, amounts reach a third party | Forbidden by `genai.py`'s rule; reviewers check `record_llm_call` |
| An event has no `_trace` (written before 2.5, or tracing off) | ✅ the consumer starts a new trace | `extract({})` gives an empty context |
| The `worker-workflows` process is killed mid-workflow | ✅ a new worker replays it; the trace continues from Temporal's stored headers | The `traceparent` lives in the workflow's headers in Temporal, not in memory |
| The worker stops normally | ✅ its last spans are flushed | `shutdown_tracing()` in `worker.py` |
| The OTel GenAI attribute names change upstream (still *Development*) | ✅ one file changes | Every name lives in `genai.py` |
| A Langfuse key is wrong | ✅ Jaeger still gets everything; only the Langfuse copy fails | Two independent span processors |

---

## 5. Why this design (short)
- **One endpoint, many backends:** the code speaks OTLP; Jaeger today, a Collector → Tempo in the cloud, with no code change (ADR-024).
- **Metadata, not text:** a trace store is outside the tenant's residency tier, so spans say what a call *was*, never what it *said*.
- **Filter by tier before it leaves:** the tier rule is enforced in code at export time, not by a setting in Langfuse.
- **Carry the trace through every hand-over:** HTTP headers, Temporal headers, the outbox payload. Without that you get five unrelated traces for one upload.

## 6. Mind map
```
upload --(FastAPI span)--> api --(Temporal header)--> worker-workflows --(child wf)--> worker-agents --(gateway span: chat model, no text)--> OTLP :4318 → Jaeger (all) + LangfuseFilter → Langfuse EU (global chat only)
approve --(outbox _trace)--> events consumer --(Temporal header)--> the same line's workflow
```

Related: ADR-024, BUILD_LOG #032, exam `../exams/2.5_TRACING.md`.

---

## 7. What the live proof changed (2.5c, 23 Nov)

The first real trace (19 spans) looked fine, but reading it closely found 8 problems the unit tests had passed. The story above is still right; these details changed:

| Before the proof | After (as built) |
|---|---|
| No SQL spans at all (the instrumentor refused SQLAlchemy 2.1.8, with only a log line) | `skip_dep_check=True` + a test; the same upload now gives **85 spans**, 68 of them SQL |
| The log line said trace `692c…`, Jaeger said `b4f4…` | The middleware and the log formatter take OTel's id: log line = trace = error body |
| `gen_ai.usage.input_tokens = 73` (fresh tokens only) | `2,405` = 74 fresh + 2,331 cache-written (the spec: SHOULD include cached) |
| Two `chat` spans per call (ours + the Anthropic SDK's own): Jaeger said "GenAI calls: 4" | SDK tracing off; exactly one GenAI span per call |
| Langfuse priced the calls itself: $0.002 vs our $0.0062 | We send our cost: Langfuse shows the same number as `llm_usage` |
| An httpx instrumentor that instrumented nothing (we use `httpx2`) | Removed |

**Lesson:** a tracing setup is only proven by opening a real trace and reading it line by line.
