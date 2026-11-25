# Proof 3.1b: a real Gmail email, pushed, stored and classified (26 Nov 2026, laptop, live)

Setup: Google Cloud project `cashflow-copilot-demo` (free trial, $1 budget alarm), Gmail API, OAuth app
in Testing (Desktop client, the test inbox as test user), Pub/Sub topic `gmail-push`
(`gmail-api-push@system.gserviceaccount.com` = Pub/Sub Publisher), push subscription
`gmail-push-to-webhook` (OIDC token from `gmail-push-signer@…`, audience = the endpoint, exponential
backoff 10–600 s) to a cloudflared quick tunnel (2026.10.7) → `POST /webhooks/gmail` on the laptop.
Processes: API, worker, worker-agents (`WORKFLOWS_BACKEND=temporal`, `LLM_MODE=live`); no Jaeger, no event bus.

```
connect      make gmail-connect: consent in the browser (gmail.readonly) → connection gmail/active,
             refresh token sealed, cursor history_id 34757, watch expires 2026-12-02; audit connection.connected
push 1       22:04:49 POST /webhooks/gmail 202: Google's "watch started" notice (received, nothing new)
email        sent from another account, subject "Dispute – damaged goods – INV-2026-0076"
push 2       22:07:42 POST /webhooks/gmail 202 (Google certs fetched, token verified, receipt stored)
fetch        email_messages 1a214c0090ec2cf8, 7,583 bytes → tenants/<t>/email/2026-11-25/<sha256>.eml
classify     22:07:47 classify_email@v1 · claude-haiku-5-5 · quarantined · 125 in / 25 out tokens ·
             $0.000265 · 1.8 s → dispute, en, confidence 0.970, status classified
events       outbox ar.email.received + ar.email.classified; audit email.classified
backfill     none: only the new email is stored (the inbox's older mail was never read)
cost         $0.000265 (LLM) · Google Cloud $0.00 (free tier; a US$50 card authorisation hold by Google, released by the bank)
```
