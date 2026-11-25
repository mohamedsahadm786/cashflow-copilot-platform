"""The mailbox's size and speed limits (phase 3.1a; values approved by the user 25 Nov 2026).

- **Largest raw email we fetch: 70 MB.** Google Workspace accepts incoming messages up to
  70 MB (support.google.com/a/answer/1366776), so nothing bigger can arrive. Over it: the
  row is kept without the message, and the tenant admin gets a task.
- **Body text kept for the extractor: 100 KB of UTF-8.** A real AR email is a few KB; the
  extractor (3.3) reads only this, so a 60 MB mail can't become a 60 MB prompt.
- **Gmail fetches: 80 a minute per mailbox** (Redis bucket `t:{t}:rl:gmail:{connection}`).
  Gmail allows 6,000 quota units per minute per user
  (developers.google.com/workspace/gmail/api/reference/quota). `messages.get` costs 20 units,
  60 with format raw/full/html (checked 25 Nov 2026); we fetch raw: 80 x 60 = 4,800,
  leaving 20 % for
  `history.list`, `watch` and any other app on the same user. Over the cap, the fetch is
  retried later by Temporal, never dropped.

The workflow timings (sync every 15 min, renew daily, page of 100, continue-as-new after 500
children) are in `cashflow.workflows.policies`.

A connector never hands over more than `MAX_RAW_EMAIL_BYTES` of data: past it, it reports
only the size (Gmail, 3.1b: the `format=raw` answer is read up to what a 70 MB message
needs in base64, and its `sizeEstimate` is checked before decoding; no separate
`format=minimal` call, which would not fit the 80 x 60 quota budget above), so a message
too large is never decoded or kept in memory.
"""

from __future__ import annotations

from cashflow.db.models.mail import BODY_TEXT_MAX_BYTES
from cashflow.ratelimit import Rule

MAX_RAW_EMAIL_BYTES = 70 * 1024 * 1024
MAX_BODY_TEXT_BYTES = BODY_TEXT_MAX_BYTES  # 100 KB; the database CHECK uses the same number
GMAIL_FETCH_RULE = Rule("M1 gmail-fetch", 80, 60)


def gmail_fetch_key(tenant_id: object, connection_id: object) -> str:
    """The Redis bucket of one mailbox: `t:{tenant}:rl:gmail:{connection}` (BLUEPRINT 17)."""
    return f"t:{tenant_id}:rl:gmail:{connection_id}"
