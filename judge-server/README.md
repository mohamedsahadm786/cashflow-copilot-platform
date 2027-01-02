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

The app's database forces row-level security and AWS gives nobody the right to skip it, so an
ordinary dump stops. `copy/export.sh` reads the data as the owner, company by company, from one
frozen moment. For every table and company it writes the number of rows and a fingerprint of their
content. After the restore the same code runs here, and one different character stops it. It also
checks that the wall between companies still stands.

## Differences from the big setup (not features)

- One copy of each part: if the machine restarts, the page is down for some minutes.
- The database and cache are on the same machine, without TLS between the parts; they have no
  address outside it. Backups once a day, no restore to an exact minute.
- All backend parts share the machine's AWS role. Other parts (Odoo, web) can't reach it.
- Images are pulled by exact digest, but nothing checks their signature again at start.
- Temporal's four services run as one process.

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
