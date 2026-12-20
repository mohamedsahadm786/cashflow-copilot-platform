# Runbook: connect a real Gmail mailbox (phase 3.1b)

What it gives you: mail that reaches the AR mailbox after you connect it is fetched, stored and
classified by the worker. Push (Pub/Sub → our webhook) tells the sync to look at once; the
15-minute schedule catches anything push missed. Mail already in the inbox is **never** read.

Facts checked on 25 Nov 2026 against Google's docs:
[Gmail push](https://developers.google.com/workspace/gmail/api/guides/push),
[Pub/Sub push authentication](https://docs.cloud.google.com/pubsub/docs/authenticate-push-subscriptions),
[Testing-status token expiry](https://support.google.com/cloud/answer/15549945),
[production readiness](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview).
The design is in `docs/BLUEPRINT.md` §15 ("Gmail as built in 3.1b").

**In the cloud (EKS, 6.6):** no tunnel and no `make gmail-connect`: a *Web application* OAuth
client, the app's Settings → Mailbox, and two per-session Google edits (docs/runbooks/aws.md
section 11, "The morning Google steps"). Since 6.6 the consent asks for `gmail.readonly` **and**
`gmail.send` (add both scopes under Data access); a mailbox connected before 6.6 reads only
and must be connected again to send replies.

## 0. What you need

| Thing | Example | Where it goes |
|---|---|---|
| A Google Cloud project | `cashflow-demo` (its **id**) | the topic name |
| The mailbox to connect | `ar@<your-domain>` | `MAILBOX=` |
| A tenant in our database | `rimalcrest` | `TENANT=` |
| `cloudflared` on the laptop | (installed separately) | a public HTTPS URL for the webhook |

## 1. Google Cloud, once per project (console.cloud.google.com)

1. **Enable the Gmail API** (APIs & Services → Library → Gmail API → Enable) and the
   **Cloud Pub/Sub API**.
2. **OAuth consent screen** (Google Auth Platform → Branding / Audience):
   - User type **External**, publishing status **Testing**.
   - Add the mailbox's Google account as a **test user**.
   - Data access: add the scope `https://www.googleapis.com/auth/gmail.readonly` only.
   - In Testing, the consent **expires after 7 days** (refresh tokens included) for any scope
     beyond openid/email/profile. When it does, the sync sets the connection to `error` and
     opens one task "Mailbox … needs to be connected again": run step 4 again.
3. **OAuth client** (Google Auth Platform → Clients → Create client): application type
   **Desktop app**. Copy its client id and secret into `.env`:
   ```
   GMAIL_OAUTH_CLIENT_ID=<id>.apps.googleusercontent.com
   GMAIL_OAUTH_CLIENT_SECRET=<secret>
   ```
   A Desktop client accepts a loopback redirect (`http://127.0.0.1:<any port>`), which is
   what `make gmail-connect` listens on. Nothing to register.
4. **Pub/Sub topic** (Pub/Sub → Topics → Create): e.g. `gmail-push`. Its full name is
   `projects/<project-id>/topics/gmail-push`.
5. **Let Gmail publish to it**: on the topic, Permissions → Add principal
   `gmail-api-push@system.gserviceaccount.com`, role **Pub/Sub Publisher**. (Google's
   requirement for Gmail push; an organisation policy that restricts sharing to your domain
   blocks it: add an exception for this account.)
6. **A service account for the push's signature** (IAM → Service accounts → Create), e.g.
   `gmail-push@<project-id>.iam.gserviceaccount.com`. No roles needed on it. You (who create
   the subscription) need **Service Account User** on it, and the Pub/Sub service agent
   (`service-<project-number>@gcp-sa-pubsub.iam.gserviceaccount.com`) needs **Service
   Account Token Creator** on it (or on the project).

## 2. The laptop: a public URL for the webhook

The API listens on port **8000** (`make api`). Gmail push needs HTTPS from the internet; a
Cloudflare quick tunnel gives a temporary `https://<random>.trycloudflare.com` URL:

```powershell
cloudflared tunnel --url http://localhost:8000
```

The URL changes every time you start it: steps 3 and the `.env` follow it. Stop the tunnel
when the demo is over.

**Each new session** (a new tunnel URL): put the new URL in `GMAIL_PUSH_AUDIENCE`, **edit** the
subscription's endpoint and audience (Cloud Shell, below; or Pub/Sub → Subscriptions → `gmail-push-to-webhook` → Edit),
then start the API (it reads `.env` at start). For the live Demo 3 the whole order (demo-live →
tunnel → gmail-connect → demo-contact → the five processes) is in `docs/demo/DEMO_M3.md`. Check: `POST https://<tunnel>/webhooks/gmail` with no
token → **401** (404 = the two push settings are missing).

### Edit the subscription from Cloud Shell (the reliable way)

On 29 Nov 2026 the console's Edit form would not change the endpoint field. Cloud Shell (the
`>_` icon at the top of console.cloud.google.com, in the project) does it in one command; set
the URL once in a shell variable so the endpoint and the audience are identical:

```bash
U=https://<random>.trycloudflare.com/webhooks/gmail
gcloud pubsub subscriptions modify-push-config gmail-push-to-webhook \
  --push-endpoint="$U" \
  --push-auth-service-account=<the service account from step 1.6> \
  --push-auth-token-audience="$U"
gcloud pubsub subscriptions describe gmail-push-to-webhook --format="value(pushConfig)"
```

The last line prints the push config: check the endpoint and the audience both equal `$U` and
`.env`'s `GMAIL_PUSH_AUDIENCE`. The retry policy is not touched. After a session the
subscription points at a dead tunnel: harmless (pushes fail and back off); edit it next time.

## 3. The push subscription (Pub/Sub → Subscriptions → Create)

- Topic: the one from step 1.4. Delivery type **Push**.
- Endpoint URL: `https://<tunnel>/webhooks/gmail`.
- **Enable authentication**: service account = the one from step 1.6; **audience** = the same
  endpoint URL (set it explicitly; it must equal `GMAIL_PUSH_AUDIENCE` character for character,
  or every push gets 401).
- **Retry policy: "Retry after exponential backoff delay"** (10 s min, 600 s max). The console's
  default "Retry immediately" would hammer the webhook while it is down.
- Then in `.env`:
  ```
  GMAIL_PUSH_AUDIENCE=https://<tunnel>/webhooks/gmail
  GMAIL_PUSH_SERVICE_ACCOUNT=gmail-push@<project-id>.iam.gserviceaccount.com
  WORKFLOWS_BACKEND=temporal
  ```
  Unset, `POST /webhooks/gmail` answers 404. With `WORKFLOWS_BACKEND=inline` a push is only
  logged (the 15-minute schedule still syncs).

## 4. Connect the mailbox

RAM: this needs Postgres (`make up-lite`) for the connect itself; the sync needs the
`core` profile (Temporal) plus `make worker` and `make agents`. One profile at a time.

```powershell
make gmail-connect TENANT=rimalcrest MAILBOX=ar@<your-domain> TOPIC=projects/<project-id>/topics/gmail-push
```

1. The browser opens Google's consent screen (the URL is printed too, in case it doesn't).
   Sign in **as the mailbox** and allow "View your email messages and settings".
2. The tool refuses, and stores nothing, if: the page was not this sign-in (`state`), Google
   granted anything other than exactly `gmail.readonly`, or you signed in as another account.
   No answer in 5 minutes → it gives up.
3. On success it watches the inbox and prints
   `connected; watching from historyId N; next: make schedules`.
4. `make schedules` creates the 15-minute sync and the daily watch renewal for the mailbox.

Reconnecting (after the 7-day expiry, or a revoked access) is the same command: the
connection is updated in place, its "reconnect" task closed, and its cursor **kept**, so mail
that arrived while it was broken is still read (if Google still has the history, about a
week; otherwise the sync opens a "history expired" task naming the time window to check by
hand).

## 5. Disconnect

```powershell
make gmail-disconnect TENANT=rimalcrest
```

Stops the watch (`users.stop`), sets the connection to `disabled` and deletes its sealed
token. To also remove the app's access at Google: https://myaccount.google.com/permissions.

## 6. Before selling (not for the demo)

`gmail.readonly` is a **restricted** scope. A public app that requests it must pass Google's
verification; unverified, users see a warning and the app is capped at 100 users. Check
Google's current requirements for restricted scopes when you start. Plan this before the first paying customer;
Testing mode with named test users is fine for demos and pilots.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET must be set` | `.env` step 1.3 |
| `Google refused the consent: access_denied` | the account is not a test user (step 1.2), or you clicked Cancel |
| `the granted scope is not exactly gmail.readonly` | an untick on the consent screen, or extra scopes on the client |
| `you signed in as X, not Y` | pick the mailbox's own account in the browser |
| `gmail watch: HTTP 403 …` | step 1.5 missing (Gmail can't publish to the topic) |
| Pushes answer 401 | `GMAIL_PUSH_AUDIENCE` / `_SERVICE_ACCOUNT` differ from the subscription's auth settings |
| Pushes answer 404 | the two push settings are unset, or the API was not restarted after editing `.env` |
| A task "needs to be connected again" | the 7-day Testing expiry or a revoked access: step 4 |

## Lessons from the first live run (26 Nov 2026, `docs/proofs/3.1b/`)
- **Billing:** Pub/Sub needs a billing account even inside the free tier. Google places a temporary
  **US$50 card authorisation** (released by the bank, usually within a week); say so before step 1.
  Add a **budget alarm of $1** with the credits ("Savings") **unticked**, so it fires on real usage,
  not only after the trial credit is gone.
- `make gmail-connect` needs the labels: `MAILBOX=<address>` (without it the tool refuses: "not a
  mailbox address: ''", and nothing changes).
- After `make demo`, the demo's **fake** mailbox connection exists next to the real one (different
  address). `make schedules` would start syncing the fake one too (110 corpus emails, classified
  with live calls if `LLM_MODE=live`). **Since 3.10, `make demo-live` (= `make demo` + the prep)
  makes it send-only** (`"inbound": false`): no schedule, no listing, never synced; it still sends
  the approved replies (`var/sent_mail/`, the real mailbox can't send until `gmail.send`, M4).
  After a plain `make demo`, run `make demo-live` (or disable the fake) before going live.
- **`make demo` / `make demo-live` empty the database, the Gmail connection included:** run
  `make gmail-connect` **after** them, every time (Google's watch on the topic survives; our
  connection row and cursor don't). The live Demo 3 order: `docs/demo/DEMO_M3.md`.
- Google sends one push right after every `watch` ("watch started"): it is received and starts nothing.
- Without Jaeger running, the `.env` OTLP endpoint makes every process log export errors
  (`localhost:4318 refused`): harmless; start `make obs-up` or unset `OTEL_EXPORTER_OTLP_ENDPOINT`.
- Testing-mode authorisation and the watch both end 7 days after connecting: the reconnect task
  appears; run `make gmail-connect` again.

## Lessons from the Demo 3 rehearsal (29 Nov 2026, `docs/proofs/3.10/`)
- **Edit the subscription from Cloud Shell** (§2): the console form wouldn't change the endpoint.
- **Gmail's own spam filter is an outside layer:** the first email from a new sender may land in
  the connected inbox's **Spam** folder, and nothing reaches us. "Report not spam" moves it to the
  Inbox, Google pushes, and (since P2-14, 21 Dec 2026) **we ingest it**: MailboxSync lists
  `historyTypes=messageAdded` **and** `labelAdded`, and "not spam" is a `labelAdded` (INBOX)
  event. (Before P2-14 it was never read: seen in 3.10 and in the 19 Dec live run.)
- The sending address is visible on screen (checked facts, Needs a person): use a dedicated demo
  account for recordings.
