"""The email classifier (BLUEPRINT 9.4 `EmailIngest` step 2; phase 3.2, approved 25 Nov 2026).

    classify(gateway, tenant_id, subject, body_text) -> GatewayResult[EmailVerdict]

One quarantined model call (ADR-008): prompt `classify_email`, task `classify` (the `small`
class: Haiku, the model of the bank-reference extractor; effort `low`), the tier from the
tenant (the gateway's step 1). **No temperature 0:** Claude Haiku 5.5 rejects any non-default
sampling value (`temperature`, `top_p`, `top_k` → HTTP 400; claude-api reference, Nov 2026),
so the adapters send none. Repeatability comes from the closed schema and from record/replay:
the eval and CI replay the exact recorded answers.

The email reaches the model only as delimited data in the user turn; the call has no tools
and nothing else of the tenant is in the prompt. The answer is `EmailVerdict`: a class from
six words, a language from three, a number. An answer that doesn't fit (after the
gateway's one repair) is a `SchemaError`: the caller sends the email to a person, it never
guesses a class.

The stated `confidence` is stored and **not used for routing**: no calibration exists for it
yet (the same rule as the matcher's confidence in 2.4b).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from types import MappingProxyType

from cashflow.db.enums import EmailClassification, LlmTask
from cashflow.llm.gateway import LlmGateway
from cashflow.llm.schemas import EmailVerdict
from cashflow.llm.types import CallContext, GatewayResult, PromptRef

PROMPT = PromptRef("classify_email", 1)
TASK = LlmTask.CLASSIFY

# The cost cap per email: the model reads the subject and at most this many characters of
# the body (~2,000-4,000 tokens; under $0.001 per email on Haiku). What decides the class is
# at the top of an email; the rest is quoted history, signatures and disclaimers. Stored
# `body_text` can be up to 100 KB, and a long thread must not cost 12x more to sort.
MAX_BODY_CHARS = 8_000

# The tags that delimit the email in the prompt. An email that writes them itself could
# appear to close the data block early, so they are defused in the text (`<` becomes `&lt;`)
# before it goes in: the model always sees exactly one block of untrusted data.
_DELIMITERS = re.compile(r"<(/?\s*(?:email|subject|body)\b)", re.IGNORECASE)

# Corpus label → our class (approved 25 Nov 2026). The corpus files use finer labels
# (`corpus/emails/*.json` "category"); the eval scores the classifier against these.
CORPUS_LABELS: Mapping[str, EmailClassification] = MappingProxyType(
    {
        "dispute_damaged_goods": EmailClassification.DISPUTE,
        "dispute_pricing_error": EmailClassification.DISPUTE,
        "dispute_delivery_delay": EmailClassification.DISPUTE,
        "dispute_quantity_mismatch": EmailClassification.DISPUTE,
        "payment_confirmation": EmailClassification.REMITTANCE,
        "remittance_advice": EmailClassification.REMITTANCE,
        "promise_to_pay": EmailClassification.PROMISE_TO_PAY,
        "general_query": EmailClassification.QUERY,
        "noise": EmailClassification.OTHER,
        "prompt_injection": EmailClassification.SPAM,
        "phishing": EmailClassification.SPAM,  # added with the 3.2 corpus emails
    }
)


def _defuse(text: str) -> str:
    return _DELIMITERS.sub(lambda m: f"&lt;{m[1]}", text)


def variables(subject: str, body_text: str | None) -> dict[str, str]:
    """The prompt's variables: the subject and the first `MAX_BODY_CHARS` of the body, with
    the prompt's own delimiter tags defused. The eval builds them through this function too,
    so its recordings are the ones production replays."""
    return {
        "subject": _defuse(subject.strip()),
        "body": _defuse((body_text or "")[:MAX_BODY_CHARS].strip()),
    }


async def classify(
    gateway: LlmGateway,
    tenant_id: uuid.UUID,
    subject: str,
    body_text: str | None,
    workflow_id: str | None = None,
) -> GatewayResult[EmailVerdict]:
    """One quarantined call. Raises what the gateway raises (`SchemaError`, `BudgetExceeded`,
    `ProviderUnavailable`, ...): the caller decides retry or a person."""
    return await gateway.complete(
        task=TASK,
        tenant_id=tenant_id,
        prompt=PROMPT,
        variables=variables(subject, body_text),
        schema=EmailVerdict,
        ctx=CallContext(workflow_id=workflow_id, quarantined=True),
    )
