# The judge server: the whole product on one machine

One AWS machine (2 CPUs, 8 GB) that does everything the big setup (Kubernetes on EKS) does, for
about a fifth of the price. Same app images, same settings, same data, same logins, all
features on. It scales less and has no second copy of anything. That is the only difference.

This folder is separate. Nothing here changes the big setup, and Argo CD never reads it.

## What is inside

| File | What it does |
|---|---|
| `compose.yaml`, `images.env`, `config/` | the product: 11 parts that run, each with a memory limit |
| `infra/` | Terraform: the machine, two CloudFront addresses (HTTPS), two private buckets |
| `host/` | on the machine: `manage.sh` (the verbs), `agent.py` (fetches them), `render.py` (settings) |
| `copy/` | the data copy: read-only export, restore, and the check of every row |
| `js.py` | what the GitHub workflow **judge-server** runs |
| `ci/` | the free proof on a GitHub machine |

There is no SSH. The workflow puts a job in a private bucket; the agent on the machine only knows
eight verbs: deploy, restore, start, stop, backup, status, measure, diagnose.

## Cost

`python judge-server/js.py cost` prints it: **about $0.112 an hour = $2.69 a day**, plus cents for
storage. The big setup costs about $10.4 (fixed part) to $12.5 a day. While both run, you pay both.

## The steps

> The owner's rule (2 January 2027): nothing touches the big setup, not even the read-only copy of
> step 4, without the owner's own yes. And the big setup is not destroyed before this server is
> made, tested, and the demo page points to it. No action here can destroy the big setup.

Run them in GitHub: **Actions → judge-server → Run workflow** (branch `main`). Each run waits for
the owner's approval.

| # | Action | `confirm` | What happens |
|---|---|---|---|
| 1 | `plan` | | shows what will be made; costs nothing |
| 2 | `up` | `yes-i-accept-charges` | makes the machine; prints its two new addresses |
| 3 | `deploy` | | settings, images, the embedding model |
| 4 | `rehearsal` | | copies the data while the big setup runs; starts everything here with the **mailbox off** |
| 5 | | | test with the checklist below |
| 6 | `cutover` | `yes-move-the-jobs` | see below |
| 7 | | | Google: new addresses (below), then reconnect the mailbox |
| 8 | | | test again, then change the demo page's `index.html` to the new address |

If step 2 works but the page does not open, run `up` again with `origin_mode` = `public`
(CloudFront then uses the machine's public name; port 80 stays closed to everyone but CloudFront,
and a secret header keeps other CloudFront customers out).

### Why there are two copies

Three parts of the product act by themselves (sync, reminders, mail). If they ran on both servers,
a customer could get the same e-mail twice. So:

- **rehearsal**: this server gets a copy with its mailbox switched **off**. Odoo is its own copy
  too, so tests here change nothing in the big setup.
- **cutover**: the three parts of the big setup are stopped first (Argo CD is paused, or it would
  start them again). Then everything is copied, Temporal's history too, and the parts start here.
  The big setup's pages stay open all the time. What was tested in the rehearsal is thrown away.
  **Anything typed into the big setup after the cutover started is not on the new server.**

Do not run `up` or `resync` of the **aws-apply** workflow after a cutover: they start the big
setup's background parts again.

### Going back

1. Point the demo page back to the big setup's address.
2. `rollback`, `confirm` = `yes-move-the-jobs-back`: this server's three parts stop first (if the
   server does not answer, the whole machine is stopped), then the big setup's start again.
3. Point Google's two settings back.

What people did on the new server after the cutover does not go back with it.

### Google (the new address is `<app>`)

1. OAuth client → Authorized redirect URIs, add:
   `<app>/api/v1/connections/gmail/callback` and `<app>/api/v1/platform/mailbox/callback`
2. Pub/Sub push subscription → endpoint **and** audience: `<app>/webhooks/gmail`

Claude users must add the connector again with the new address `<app>/mcp`.

### Every day

- A backup goes to the private bucket at 02:30 Dubai time and is kept 14 days. `backup` makes one now.
- `status` = what runs. `measure` = memory of each part. `diagnose` = the last errors.
- `stop-jobs`, `stop`, `start`. A stopped product keeps its data; the machine still costs money.
- `down`, `confirm` = `yes-destroy-the-judge-server`: the machine, its data **and its backups** are gone.
- Security updates install by themselves. The machine never restarts by itself.

## How the copy is checked

The copy must be the same, not only as long. Every check stops the copy when it fails, and the
log shows pass or fail and counts, never a value.

| What | How it is compared |
|---|---|
| The app's database (logins, names, invoices, disputes, contracts' text, audit log, settings) | one checksum per table and company, over the full content of every row |
| Both Odoo databases | one checksum per table |
| Temporal's two databases (cutover only) | one checksum per table |
| Uploaded files (contracts, bank files) | SHA-256 of every file, read back from both buckets |
| Odoo's own files | SHA-256 of every file |
| The sealed logins (Odoo, Gmail, Salesforce, mail sender, staff phone codes) | each is opened with the app's own code and the same AWS key |
| The wall between companies | row-level security forced on every table; the app sees one company at a time |

The app's database forces row-level security and AWS gives nobody the right to skip it, so an
ordinary dump stops. `copy/export.sh` reads the data as the owner, company by company, from one
frozen moment.

**Changed on purpose, after the checks:** Odoo's own web address; the address inside a connection
that used Odoo's old public address; Temporal's list of running machines (emptied); and in a
rehearsal the mailbox is off and Temporal starts empty.

## Every difference from the big setup

None of these is a feature.

- **Addresses:** new ones for the app and Odoo (the submitted link stays). So: Google's two
  settings change, Claude must be connected again, and links in e-mails sent before the switch
  (invitations, password resets) open the old address.
- **Not copied:** Redis (counters for rate limits, short caches; the AI spending counter is rebuilt
  from the database). New passwords for the databases and Redis; nobody types them.
- **One copy of each part.** If the machine restarts, the page is down for some minutes.
- **Database and cache on the same machine**, without TLS between the parts; no address outside it.
  Backup once a day, no restore to an exact minute. pgvector 0.8.7 here, 0.8.6 on RDS.
- **One AWS role** for all backend parts. Other parts (Odoo, web) can't reach it.
- **No signature check at start.** Images are pulled by exact digest from our private registry.
- **No Kubernetes, Argo CD or automatic scaling.** Temporal's four services run as one process.

## Memory

Measured on a GitHub machine limited to what the real one leaves for the product (7,100 MiB, 2
CPUs), on 2 January 2027, with every feature on. "Busy" = four minutes of 100 embeddings, real
Odoo sign-ins and lists, and every page of the app at once: 9,982 requests, no server error.

| Part | Quiet, MiB | Busy, MiB | Highest, MiB | Limit, MiB |
|---|---|---|---|---|
| worker-agents (search by meaning) | 903 | 2,187 | 2,410 | 3,584 |
| postgres | 268 | 283 | 615 | 768 |
| api | 211 | 213 | 322 | 512 |
| worker-workflows | 133 | 133 | 147 | 512 |
| odoo | 120 | 124 | 131 | 1,024 |
| events | 106 | 106 | 120 | 384 |
| mcp | 102 | 102 | 122 | 320 |
| temporal | 98 | 106 | 111 | 512 |
| redis, web, proxy | 19 | 19 | 35 | 320 |
| **together** | **1,960** | **3,273** | | |
| together, highest moment, file cache included | | | **4,861 of 7,100** | |

No swap was used and nothing was stopped for memory. Docker and the agent need about 600 MiB more.
Not in this measurement: the real AI calls, Gmail and Salesforce (small), and your real data.

## Checklist (big next to small)

Fill it in during the tests. CI = proved on a GitHub machine with test data, before AWS.

| Feature | CI | Big | Small, rehearsal | Small, after cutover |
|---|---|---|---|---|
| The page opens, Omar signs in with his own password | with a test user | | | |
| Dashboard, invoices, audit log (chain unbroken) | yes | | | |
| Payments: upload a bank file, rules match it | yes | | | |
| Payments: AI suggestion, approve, posted in Odoo | no (needs the AI) | | | |
| Disputes: D-2027-0001 with its clause and credit note | no (your data) | | | |
| Disputes: a new one from an e-mail | no (Gmail, AI) | | off on purpose | |
| Search by meaning in past cases | the model and its vectors: yes | | | |
| Reminders: a draft appears, approve | schedule only | | | |
| Documents: upload a PDF, it becomes Ready | upload only | | | |
| Gmail: receive and send | no | | off on purpose | |
| Odoo: sign in, see the credit note | sign-in page, sync | | | |
| Ask in Claude | address and refusal without login | | | |
| Approvals: limit, second person | no | | | |
| Password reset e-mail | request accepted | | | |
| Platform page: staff sign-in with the phone code | no | | | |

**Not proved before the real machine exists:** CloudFront reaching this machine, the pull from
ECR, KMS opening the copied connections, the export from the real database, `cutover` and `rollback`
against the real cluster, Gmail, Salesforce, the AI.
