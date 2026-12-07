# cashflow-connect: Kafka Connect for Strimzi with the Debezium Postgres connector (6.2b, ADR-038).
#
#   docker build -t cashflow-connect:dev deploy/connect        (make images / make k3d-images)
#
# Built FROM Strimzi's own Kafka image for operator 1.3.1 + Kafka 4.3.2 (the image the
# operator would run for `version: 4.3.2`), so the KafkaConnect resource uses it with
# `spec.image`. Not Strimzi's `spec.build`: since 1.3.0 that needs Buildah in the cluster plus a
# registry to push to; building in CI keeps one scanned, size-gated image like the other three.
#
# The plugin comes from Maven Central and is verified twice before it is unpacked: the SHA-256
# pinned here (BuildKit `ADD --checksum`, = Maven Central's own .sha256) and Maven Central's
# published SHA-512. The runtime keeps Strimzi's user (uid 1001, numeric, non-root).

# ------------------------------------------------------------------------------ fetch
# The 6.1 backend base (has sha512sum and tar), by digest; only used to verify + unpack.
FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS plugin

# Debezium 3.7.1.Final (6 Nov 2026), Postgres connector plugin archive (Maven Central):
# io/debezium/debezium-connector-postgres/3.7.1.Final/debezium-connector-postgres-3.7.1.Final-plugin.tar.gz
ARG DEBEZIUM_VERSION=3.7.1.Final
ARG DEBEZIUM_SHA512=d118c8eb994153c9cb687ee9071d09d07b5a03aafc03f5d898bd8ffa86ba801342be30723736f8d2803ae4a708a33295335f54d9f1af99d8c348461579a85868

ADD --checksum=sha256:0b2ec2bb5b84dacf4501773aca754bba05c299ca2ae278985f1af260460af955 \
    https://repo1.maven.org/maven2/io/debezium/debezium-connector-postgres/3.7.1.Final/debezium-connector-postgres-3.7.1.Final-plugin.tar.gz \
    /tmp/debezium-postgres.tar.gz

# Guava 33.7.2-android (29 Sep 2026), replacing the image's 33.5.0-android in /opt/kafka/libs:
# Trivy (7 Dec 2026 scan of the pinned base) reports a HIGH CVE (CVE-2026-102554) fixed in
# 33.7.2. Same major and flavour (binary compatible); verified like the plugin (SHA-256 + SHA-512).
ARG GUAVA_SHA512=3673d56efbab0384ddf1f3b564b09fd4439b132aee914e57bd0867b4fc43a6751246c4a74c5057c0b8440d1be20142bb838880e7783d6f9efea2a0eb6ba7c252
ADD --checksum=sha256:b949fe975a32421c1a2633c07a4f1578b462f2f467668aa0a4023c5ff7c4a808 \
    https://repo1.maven.org/maven2/com/google/guava/guava/33.7.2-android/guava-33.7.2-android.jar \
    /libs/guava-33.7.2-android.jar

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
RUN echo "${DEBEZIUM_SHA512}  /tmp/debezium-postgres.tar.gz" | sha512sum -c - \
    && mkdir -p /plugins/debezium-postgres \
    && tar -xzf /tmp/debezium-postgres.tar.gz -C /plugins/debezium-postgres --strip-components=1 \
    && test -f "/plugins/debezium-postgres/debezium-connector-postgres-${DEBEZIUM_VERSION}.jar" \
    && rm -f /plugins/debezium-postgres/*.md /plugins/debezium-postgres/README* \
    && echo "${GUAVA_SHA512}  /libs/guava-33.7.2-android.jar" | sha512sum -c -

# ------------------------------------------------------------------------------ runtime
# quay.io/strimzi/kafka:1.3.1-kafka-4.3.2 (rebuilt by Strimzi on 19 Nov 2026; the tag's
# multi-arch index, by digest). UBI 9 minimal, Java 21, Kafka 4.3.2 at /opt/kafka.
FROM quay.io/strimzi/kafka:1.3.1-kafka-4.3.2@sha256:bc23e15a057a5e26e19b10eaa5be4d727b2483a1fe63f9645dcbeca4116d1013

ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=unknown
LABEL org.opencontainers.image.title="cashflow-connect" \
      org.opencontainers.image.description="Kafka Connect 4.3.2 (Strimzi 1.3.1) with the Debezium 3.7.1.Final Postgres connector" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}" \
      io.debezium.version="3.7.1.Final"

USER 0
# The distribution's security updates at build time (as the other images, ADR-036), and the
# parts of Strimzi's all-in-one Kafka image a Connect worker never runs (Cruise Control, the
# Kafka Exporter): less to scan, less to patch.
RUN microdnf -y --setopt=install_weak_deps=0 --setopt=tsflags=nodocs upgrade \
    && microdnf clean all \
    && rm -rf /opt/cruise-control /opt/kafka-exporter /var/cache/yum \
    && test -f /opt/kafka/libs/guava-33.5.0-android.jar \
    && rm -f /opt/kafka/libs/guava-33.5.0-android.jar

# Strimzi's plugin path (`plugin.path` is set by the operator; it can't be changed): one folder
# per plugin. Readable by everyone, writable by no one (the root fs may be read-only).
COPY --from=plugin --chown=0:0 --chmod=0755 /plugins/ /opt/kafka/plugins/
COPY --from=plugin --chown=0:0 --chmod=0644 /libs/guava-33.7.2-android.jar /opt/kafka/libs/

USER 1001
