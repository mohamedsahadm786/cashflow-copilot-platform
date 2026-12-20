"""Task queues, timeouts and retries (BLUEPRINT 9.1, 9.2; approved 19 Nov 2026).

| Activity kind              | Start-to-close | Retry                                      |
|----------------------------|----------------|--------------------------------------------|
| DB / S3 (`io`)             | 30 s           | 1 s, x2, max 60 s, 6 attempts              |
| Connector (Odoo, SFTP, ...) | 60 s           | 2 s, x2, max 5 min, 10 attempts            |
| LLM (`llm`)                | 120 s          | 3 attempts (the gateway retries inside)    |

Why not Temporal's defaults (1 s, x2, max 100 s, **unlimited** attempts, no timeout of their
own)? An activity that can never succeed (a bug, a deleted row) would retry forever and hide
the problem. A bounded count fails the workflow visibly; the error then shows in the UI and
the logs, and someone fixes the cause.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio.common import RetryPolicy

WF_QUEUE = "wf"  # workflow code (deterministic)
IO_QUEUE = "io"  # activities that touch Postgres, S3, Odoo, mail, SFTP
LLM_QUEUE = "llm"  # activities that call the gateway (2.4)

# Errors that retrying can't fix: fail at once (class names, as Temporal matches them).
NON_RETRYABLE = ["ValidationError", "PermanentConnectorError", "TenantSuspended", "SyncError"]

IO_TIMEOUT = timedelta(seconds=30)
IO_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=6,
    non_retryable_error_types=NON_RETRYABLE,
)

CONNECTOR_TIMEOUT = timedelta(seconds=60)
CONNECTOR_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=5),
    maximum_attempts=10,
    non_retryable_error_types=NON_RETRYABLE,
)

LLM_TIMEOUT = timedelta(seconds=120)
LLM_RETRY = RetryPolicy(maximum_attempts=3, non_retryable_error_types=NON_RETRYABLE)

# CashApplication: the first reminder after 3 days without a decision, then one a day.
FIRST_REMINDER = timedelta(days=3)
NEXT_REMINDER = timedelta(days=1)

# BankStatementIngest starts its CashApplication children in batches of this size.
CHILD_BATCH = 20

# ErpSync: one activity for the whole incremental sync, alive as long as it heartbeats (one
# heartbeat per committed batch of 50). A crash resumes from the cursor of the last batch.
ERP_SYNC_TIMEOUT = timedelta(minutes=15)  # = the schedule's interval
ERP_HEARTBEAT = timedelta(seconds=60)

# CrmSync (4.0): like ErpSync, one activity alive while it heartbeats (one per batch).
CRM_SYNC_TIMEOUT = timedelta(minutes=15)  # = the schedule's interval
CRM_HEARTBEAT = timedelta(seconds=60)
CRM_SYNC_EVERY = timedelta(minutes=15)
# The daily review: a deal's close date moves into or out of the window as days pass, and a
# deal deleted past the recycle bin only shows in a full list of open deals.
CRM_DAILY_EVERY = timedelta(hours=24)

# Schedules (BLUEPRINT 9.3; agreed 19 Nov 2026).
ERP_SYNC_EVERY = timedelta(minutes=15)
BANK_POLL_EVERY = timedelta(minutes=10)
CATCHUP_WINDOW = timedelta(minutes=10)  # Temporal's default is 1 year: no backlog after an outage
JITTER = timedelta(seconds=60)  # 1,000 tenants must not all start at :00

# The AI step makes two model calls (extract, then match): twice the LLM timeout.
AI_SUGGEST_TIMEOUT = 2 * LLM_TIMEOUT
LLM_CONCURRENCY = 4  # model calls at once per worker-agents process (provider rate limits)

# The AR mailbox (phase 3.1a; values approved 25 Nov 2026). Size and speed limits are in
# `cashflow.mail.limits`.
# Catch-up sync per mailbox. Push (the Gmail watch) is the fast path; this catches anything a
# lost or late push missed. Gmail: "notifications may be delayed or dropped", so poll too
# (developers.google.com/workspace/gmail/api/guides/push).
MAIL_SYNC_EVERY = timedelta(minutes=15)
# Renew the watch daily: it expires after 7 days, and Google recommends calling watch daily.
MAIL_RENEW_EVERY = timedelta(hours=24)
MAIL_PAGE_SIZE = 100  # message ids per `mail_list_new` (one history.list page)
# A sync run starts at most this many EmailIngest children, then continues as new with the
# saved cursor: the history stays small (each child start is a few events).
MAIL_CONTINUE_AS_NEW_AFTER = 500
# fetch_email: a rate-limited fetch comes back after a spread-out wait (`next_retry_delay`),
# so 500 children of one burst take their turn at 80/minute instead of all failing. More
# attempts than a plain connector call, still bounded (a burst of ~1,000 drains in time).
MAIL_FETCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=5),
    maximum_attempts=30,
    non_retryable_error_types=NON_RETRYABLE,
)

# DisputeTriage (3.6): the agent's own wall-time budget is 60 s (BLUEPRINT 14), plus its
# evidence writes and the final store; start-to-close leaves a margin above it. The heartbeat
# comes after every model turn and tool call, so a dead worker is noticed in 30 s.
DISPUTE_RECOMMEND_TIMEOUT = timedelta(seconds=150)
DISPUTE_HEARTBEAT = timedelta(seconds=30)

# CreditNoteSaga (3.7, approved 27 Nov 2026): with an ASP connected, wait this long for the
# credit note's MLS status, then a task for a person (the saga keeps waiting). The waits for
# a person's approval (a dispute decision, a reply) remind like CashApplication's: after
# FIRST_REMINDER, then every NEXT_REMINDER.
EINVOICE_WAIT = timedelta(hours=48)

# Collections (4.1, approved 30 Nov 2026). The scan runs daily per tenant; a case's loop
# continues as new after this many turns (each turn = one evaluate + at most one draft, send
# or timer: ~10 history events), so a case paused for months keeps a small history. A
# failed draft or an unsendable send is tried again after a day (or on a signal).
COLLECTIONS_SCAN_EVERY = timedelta(hours=24)
COLLECTION_TURNS = 40
COLLECTION_RETRY_AFTER = timedelta(days=1)

# DocumentIndex (P2-11, approved 21 Dec 2026): one activity on the `llm` queue (the section
# summaries are model calls) that parses, summarizes and writes the tree. 300 pages of short
# sections at 4 calls at once fit well inside 5 minutes. Retried twice for an outage (after
# 5 s, then 10 s); an unreadable file or a used-up budget is not retried: the activity marks
# the upload failed itself.
DOCUMENT_INDEX_TIMEOUT = timedelta(minutes=5)
DOCUMENT_INDEX_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=2.0,
    maximum_attempts=3,
    non_retryable_error_types=NON_RETRYABLE,
)
