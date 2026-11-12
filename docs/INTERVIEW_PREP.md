# INTERVIEW_PREP.md

Filled in as phases complete. Every answer should cite real numbers from this project (eval scores, costs, latencies, drill results). Write each answer in your own words: you must be able to say it without notes.

## The 10 questions this project will attract (research H)
1. **Why Kafka?** What breaks with a Postgres outbox alone, and at what volume do you need Kafka? *(after phase 7.5)*
2. **A poison message arrives at 2am.** Walk through idempotency, retries and the DLQ. *(after 5.3, 5.5)*
3. **Why Kubernetes instead of ECS or Compose?** What did it cost in operations? *(after 6.2, 6.9)*
4. **What is the cost per tenant per month?** Where is the vLLM vs API break-even? *(after 6.9, 8.3)*
5. **How do you know the dispute agent is right?** Show the eval set and a regression you caught. *(after 2.6, 3.6)*
6. **How is tenant isolation enforced?** What happens if the middleware is bypassed? *(after 1.3)*
7. **What are your RPO and RTO?** Have you restored a backup? *(after 6.8)*
8. **The schema is wrong and you can't migrate for 6 months.** What do you do? *(practise after 1.2)*
9. **What would you delete to ship in two weeks?** *(any time; see the ADR removal triggers)*
10. **Which parts did AI write?** Explain the trickiest one without looking. *(every phase)*

## Per-ADR "why" answers
One short paragraph per ADR in `docs/DECISIONS.md`, written after building it.

## Answers drafted during the course
- **"Your ERP already has customer contacts. Why integrate a CRM too?"** The ERP knows *who to bill*; the CRM knows *the relationship*: account owner, tier, and whether Sales is closing a new deal right now. Dunning tone and timing depend on that. Example: a firm reminder to a customer with an AED 2M deal in negotiation is paused and routed to the account owner (a "sales hold"). The product still runs without a CRM, because many mid-market firms don't have one (ADR-021).
- **"Did you self-host the model or use an API?"** Both, on purpose. Day to day the gateway calls APIs: cheaper at low volume, better quality, nothing idle. Self-hosted vLLM is a residency tier for regulated tenants; I measured where it breaks even (phase 8.3) and turned it off after each benchmark (ADR-014).

## Answers from the build
- **"What is a healthcheck for? Why Compose profiles?"** (phase 0.6) A healthcheck answers "is this service ready to do work?", not just "is the process running?". Postgres can be running and still be replaying its log. `docker compose up --wait` and `depends_on: condition: service_healthy` use it, so nothing talks to a service before it's ready. In Kubernetes the same idea becomes readiness and liveness probes. My stack once showed 'healthy' while the storage service had no healthcheck at all, because `--wait` treats a container without one as ready. Profiles group services so I start only what a task needs: `core` is about 123 MB idle on my 8 GB laptop, and Odoo, Kafka or the Grafana stack come in their own profiles, one at a time.
- **"How do your database roles work?"** (phase 0.6) Two roles. `cashflow_migrator` owns the schema and is used only by migrations. `cashflow_app` is what the API uses: no superuser, no BYPASSRLS, no DDL. Default privileges give it row rights on every new table automatically. I proved it with negative tests: the app's `CREATE TABLE` is denied, and its `DROP TABLE` fails with "must be owner". Row-level security (phase 1.3) only works because the app role can't bypass it.
- **"Liveness vs readiness: what does each check?"** (phase 1.1) Liveness asks "is the process stuck?" and checks nothing outside it. If it checked Postgres, one database blip would make Kubernetes restart every API pod at the same moment. Readiness asks "can I take traffic now?" and checks what the API really uses (Postgres `SELECT 1`, Redis `PING`), with a 2 s timeout each, so a hung dependency gives a fast 503 instead of a hung probe. A failing readiness check only takes the pod out of the load balancer; it doesn't restart it. I proved it by stopping Redis: 503 in 10 ms, naming `redis`, then 200 again when it came back.
- **"What happens if a secret is missing at deploy time?"** (phase 1.1) The process refuses to start and prints one list of every missing or invalid setting: names and reasons, never the values. Crashing at start is better than running half-configured and failing on the first customer request. There are also rules no type can express: the app refuses to connect as a role that could bypass row-level security, and prod refuses the laptop master key.
- **"How do you trace one request through your logs?"** (phase 1.1) A middleware gives every request a trace_id (continuing the caller's W3C `traceparent` if it sent one) and a request ID, and binds them in a ContextVar. Every log line in that request carries them, and error responses return the trace_id, so a user's error message leads straight to the log. ContextVars are per asyncio task, so concurrent requests can't mix; I test that with 100 requests in flight at once.
- **"Why NUMERIC and not float for money? Why composite foreign keys?"** (phase 1.2) Float is binary: `0.1 + 0.2` is `0.30000000000000004`, and over thousands of bank lines the totals drift by fils. NUMERIC is exact decimal; my test subtracts 0.10 and 0.20 from 0.30 and gets exactly 0.00. A plain FK `invoices.customer_id → customers.id` only checks that *some* customer has that id, not that it's the same tenant's. A composite FK `(tenant_id, customer_id) → customers(tenant_id, id)` makes a cross-tenant link impossible even with a bug; I have a test that tries it and gets rejected.
- **"Tell me about a bug the database caught."** (phase 1.2) A CHECK meant to force an amount on money approval limits accepted NULL. `max_amount > 0` is NULL when the amount is NULL, `false OR NULL` is NULL, and a CHECK only rejects FALSE. My constraint tests caught it; the fix adds `IS NOT NULL`, and I audited every other CHECK on a nullable column.
- **"Why must every migration have a downgrade, and how do you prove it?"** (phase 1.2) A bad deploy must be reversible. CI runs upgrade → downgrade to nothing → upgrade again in a throwaway database, then compares the database with the models, so a forgotten migration or a model changed without one fails the build.
- **"How do you guarantee tenant isolation even if a developer forgets a WHERE clause?"** (phase 1.3) Postgres row-level security. Every tenant table has `FORCE ROW LEVEL SECURITY` and a policy `tenant_id = app.tenant_id`; each transaction sets that value locally from the verified token, so the database adds the filter to every query and checks every write. It fails closed: no tenant → 0 rows. The app role has no BYPASSRLS and can't turn it off. I proved it with 13 tests as the app role (including "the same pooled connection doesn't leak"), and mutation-tested them: with RLS off on one table, my own cleanup code tried to delete another tenant's customers.
- **"What happens if the middleware that sets the tenant is bypassed?"** (phase 1.3) Then no tenant is set, and every query returns 0 rows and every write fails. Nothing leaks, because the protection is in the database, not the middleware. The setting is transaction-local, so it can't survive into the next request on a pooled connection either.
- **"Some requests come in before you know the tenant (login, webhooks). How?"** (phase 1.3) A few narrow SECURITY DEFINER functions return only the columns needed. They're owned by a NOLOGIN role with BYPASSRLS, not by the app and not by the table owner (FORCE would make an owner-owned function see nothing), with a fixed search_path and EXECUTE for the app role only.

## FDE decomposition practice
Practise breaking vague customer problems into parts, using this project's domain:
- "Our DSO went up 15 days this quarter. Fix it."
- "We're moving from Tally to SAP B1 next month; keep collections running."
- "Our bank changed its statement format overnight."
- "The CFO wants AI to send reminders automatically. Should we?"
