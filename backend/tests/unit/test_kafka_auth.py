"""6.2b (ADR-038): every Kafka client of ours authenticates the same way.

The Strimzi cluster has one listener: TLS + SCRAM-SHA-512. The settings carry the user, its
password and the cluster CA; `kafka_run.connection` turns them into librdkafka settings, and
every client (consumers, the DLQ producer, the replay / backfill tools) is built from it.
The laptop's Compose broker stays PLAINTEXT on loopback: the defaults change nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cashflow.config import AppEnv, EventsBackend, KafkaSecurityProtocol
from cashflow.events import kafka_run
from cashflow.events.kafka_run import (
    MissingTopics,
    connection,
    consumer_config,
    ensure_topics,
    producer_config,
)
from tests.conftest import make_settings

STRIMZI = "cashflow-kafka-bootstrap.kafka.svc.cluster.local:9093"


def sasl_ssl(tmp_path: Path, **more: Any) -> dict[str, Any]:
    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\n", encoding="ascii")
    return {
        "kafka_bootstrap_servers": STRIMZI,
        "kafka_security_protocol": "SASL_SSL",
        "kafka_sasl_username": "cashflow-erp-writer",
        "kafka_sasl_password": "s3cret-for-the-test",
        "kafka_ssl_ca_location": str(ca),
    } | more


def test_the_laptop_default_is_plaintext_and_unchanged() -> None:
    conf = connection(make_settings())
    assert conf == {"bootstrap.servers": "localhost:9092", "broker.address.family": "v4"}


def test_sasl_ssl_carries_user_password_mechanism_and_the_cluster_ca(tmp_path: Path) -> None:
    conf = connection(make_settings(**sasl_ssl(tmp_path)))
    assert conf["bootstrap.servers"] == STRIMZI
    assert "broker.address.family" not in conf  # not a localhost address
    assert conf["security.protocol"] == "SASL_SSL"
    assert conf["sasl.mechanism"] == "SCRAM-SHA-512"
    assert conf["sasl.username"] == "cashflow-erp-writer"
    assert conf["sasl.password"] == "s3cret-for-the-test"
    assert conf["ssl.ca.location"] == str(tmp_path / "ca.crt")
    # The broker's certificate must name the host we dialled (no silent MITM).
    assert conf["ssl.endpoint.identification.algorithm"] == "https"


@pytest.mark.parametrize("build", [lambda s: consumer_config(s, "signaller"), producer_config])
def test_every_client_config_is_built_on_the_same_connection(tmp_path: Path, build: Any) -> None:
    settings = make_settings(**sasl_ssl(tmp_path))
    conf = build(settings)
    for key, value in connection(settings).items():
        assert conf[key] == value
    if "partitioner" in conf:  # the producer still hashes keys like Debezium (5.3 lesson)
        assert conf["partitioner"] == "murmur2_random"


def test_the_tools_use_the_shared_connection() -> None:
    """dlq replay, backfill, the proofs and the drill import `connection` / `producer_config`
    from kafka_run, never a config of their own (a guard against a client without auth)."""
    src = Path(kafka_run.__file__).parent
    for name in ("dlq.py", "backfill.py", "kafka_consumers_proof.py", "chaos_drill.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert "bootstrap.servers" not in text, name
        assert "from cashflow.events.kafka_run import" in text, name


def test_sasl_without_a_password_is_refused_at_start(tmp_path: Path) -> None:
    values = sasl_ssl(tmp_path)
    del values["kafka_sasl_password"]
    with pytest.raises(ValidationError, match="KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD"):
        make_settings(**values)


def test_credentials_with_plaintext_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="would not send them"):
        make_settings(kafka_sasl_username="u", kafka_sasl_password="p")  # noqa: S106


def test_a_missing_ca_file_is_named_at_start(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="KAFKA_SSL_CA_LOCATION"):
        make_settings(**sasl_ssl(tmp_path, kafka_ssl_ca_location=str(tmp_path / "nope.crt")))


def test_prod_kafka_mode_refuses_anything_but_sasl_ssl(tmp_path: Path) -> None:
    prod = {
        "app_env": AppEnv.PROD,
        "kms_key_id": "arn:aws:kms:me-central-1:111122223333:key/test",
        "local_master_key": None,
        "llm_mode": "live",
        "events_backend": EventsBackend.KAFKA,
        # 6.6: prod refuses static S3 keys (Pod Identity); the test's subject is Kafka.
        "s3_access_key": None,
        "s3_secret_key": None,
    }
    with pytest.raises(ValidationError, match="SASL_SSL"):
        make_settings(**prod)
    ok = make_settings(**prod | sasl_ssl(tmp_path))
    assert ok.kafka_security_protocol is KafkaSecurityProtocol.SASL_SSL


class _Meta:
    def __init__(self, topics: list[str]) -> None:
        self.topics = dict.fromkeys(topics)


class _Admin:
    created: list[Any]

    def __init__(self, conf: dict[str, Any]) -> None:
        self.conf = conf
        _Admin.created = []

    def list_topics(self, timeout: float) -> _Meta:
        return _Meta(["cashflow.invoice"])

    def create_topics(self, new: list[Any]) -> dict[str, Any]:  # pragma: no cover - must not run
        _Admin.created = new
        return {}


def test_topics_as_code_never_creates_and_names_what_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kafka_run, "AdminClient", _Admin)
    s = make_settings(kafka_create_topics=False)
    with pytest.raises(MissingTopics, match=r"cashflow\.dlq\.erp-writer"):
        ensure_topics(s, ["cashflow.invoice"], ["cashflow.dlq.erp-writer"])
    assert _Admin.created == []
    assert ensure_topics(s, ["cashflow.invoice"], []) == []
