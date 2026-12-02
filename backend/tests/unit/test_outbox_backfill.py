"""`make outbox-backfill` (5.5): a backfilled outbox row is the message Debezium's router makes."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from types import SimpleNamespace

import pytest

from cashflow.events import contracts
from cashflow.events.backfill import iso, message, when
from cashflow.events.kafka_consumers import Raw, parse


def test_a_backfilled_row_is_the_router_message_and_a_consumer_reads_it() -> None:
    tenant, aggregate, event = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    payload = contracts.schema("ar.payment.applied")["examples"][0]
    row = SimpleNamespace(
        id=event,
        tenant_id=tenant,
        event_type="ar.payment.applied",
        schema_version=1,
        aggregate_type="invoice",
        aggregate_id=aggregate,
        partition_key=f"{tenant}:{aggregate}",
        occurred_at=dt.datetime(2026, 12, 2, 14, 5, 31, 482913, tzinfo=dt.UTC),
        payload=payload,
    )
    topic, key, value, headers = message(row)
    assert topic == "cashflow.invoice" and key == f"{tenant}:{aggregate}".encode()
    names = dict(headers)
    assert names["id"] == str(event) and names["tenant_id"] == str(tenant)
    assert names["event_type"] == "ar.payment.applied" and names["schema_version"] == "1"
    envelope = json.loads(value)
    assert envelope["occurred_at"] == "2026-12-02T14:05:31.482913Z"
    assert contracts.errors(contracts.schema(contracts.ENVELOPE), envelope, strict=True) == []
    raw_headers = tuple((k, str(v).encode()) for k, v in headers)
    parsed = parse(Raw(topic, 0, 0, key, value, raw_headers))
    assert (parsed.event_id, parsed.tenant_id, parsed.payload) == (event, tenant, payload)


def test_times_need_a_zone() -> None:
    assert iso(when("2026-12-02T18:00:00+04:00")) == "2026-12-02T14:00:00.000000Z"
    with pytest.raises(Exception, match="time zone"):
        when("2026-12-02T18:00:00")
