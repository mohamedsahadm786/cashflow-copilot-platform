"""All settings, read from the environment (docs/BLUEPRINT.md section 3).

Rules:
- No setting has a secret default. A missing secret stops the process at start with one clear
  message that lists every problem (see `load_settings`).
- Secrets are `SecretStr`, so they never show up in logs, reprs or tracebacks.
- Provider and SSO keys are optional: empty means "that integration is off". The code that
  uses one (LLM gateway, OIDC login) refuses to run without its key.
- On the laptop the values come from the repo-root `.env`; in the cloud from Secrets Manager /
  Key Vault through External Secrets (plain environment variables, no file).
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

from cashflow.db.enums import LlmMode


def _repo_root() -> Path:
    """Where repo-relative paths start (`.env`, `var/`, `corpus/`, the LLM recordings).

    Laptop and CI: the checkout (the package is installed editable from `backend/src`).
    Container image (6.1, ADR-036): the package lives in site-packages, so `__file__` says
    nothing about a checkout; the image sets CASHFLOW_HOME=/app. Nothing under it is baked
    in: every runtime file the app needs (prompts, models.toml, event schemas, migrations,
    calibrations) is package data, and the dev-only extras (corpus for the fake connectors,
    recordings for replay) are mounted there when wanted."""
    if home := os.environ.get("CASHFLOW_HOME"):
        return Path(home)
    return Path(__file__).resolve().parents[3]


REPO_ROOT = _repo_root()

# Roles that must never be used by the running application (BLUEPRINT §4.1).
FORBIDDEN_APP_DB_USERS = frozenset({"postgres", "cashflow_migrator", "cashflow_debezium"})


class AppEnv(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


class EventsBackend(StrEnum):
    POSTGRES = "postgres"
    KAFKA = "kafka"


class KafkaSecurityProtocol(StrEnum):
    """librdkafka's `security.protocol` (6.2b, ADR-038)."""

    PLAINTEXT = "PLAINTEXT"
    SSL = "SSL"
    SASL_SSL = "SASL_SSL"
    SASL_PLAINTEXT = "SASL_PLAINTEXT"


class KafkaSaslMechanism(StrEnum):
    SCRAM_SHA_512 = "SCRAM-SHA-512"
    SCRAM_SHA_256 = "SCRAM-SHA-256"


class WorkflowsBackend(StrEnum):
    """Who runs a bank file's matching after the upload (BLUEPRINT 9).

    inline   = the API request itself (no Temporal needed: tests, `make up-lite`, the demo)
    temporal = the `BankStatementIngest` workflow on the workers (`make up` + `make worker`)
    """

    INLINE = "inline"
    TEMPORAL = "temporal"


class PlatformMailerKind(StrEnum):
    """How platform e-mails (invitations, 6.6d password resets) are sent (ADR-043)."""

    NONE = "none"
    LOG = "log"
    FILE = "file"
    SES = "ses"
    GMAIL = "gmail"  # 6.6d: the platform mailbox connected in the console (gmail.send only)


class GlobalPrimary(StrEnum):
    """The `global` tier's first provider (ADR-031). Both reach Anthropic's models: directly,
    or through OpenRouter pinned to Anthropic. The rest of the tier stays in models.toml order."""

    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env also holds Compose-only values (POSTGRES_PASSWORD, ...)
        env_ignore_empty=True,  # `KEY=` in .env means "not set", not "the empty string"
        frozen=True,
    )

    app_env: AppEnv = AppEnv.DEV
    log_level: str = "INFO"
    service_name: str = "api"
    as_of_date: dt.date | None = None

    # --- data stores (required: the API can't do anything without them)
    database_url: SecretStr
    database_migrator_url: SecretStr | None = None  # Alembic only; the API never uses it
    redis_url: SecretStr
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    workflows_backend: WorkflowsBackend = WorkflowsBackend.INLINE
    s3_endpoint_url: str | None = None  # None = real AWS S3
    s3_region: str = "me-central-1"  # AWS UAE; the laptop sets us-east-1 (RustFS)
    s3_bucket: str
    # Static keys: RustFS on the laptop / k3d only. On AWS both stay unset and boto3 takes the
    # pod's own short-lived credentials from its default chain (EKS Pod Identity, 6.6 ADR-042);
    # prod refuses static keys (`_check_rules`).
    s3_access_key: SecretStr | None = None
    # validate_default: the pair rule (below) runs even when this one is missing, so a start
    # error names it next to every other problem.
    s3_secret_key: SecretStr | None = Field(default=None, validate_default=True)
    # The Region of the AWS APIs other than S3 (KMS today). None = from KMS_KEY_ID's ARN, else
    # boto3's own chain (AWS_DEFAULT_REGION). The field reads AWS_REGION, the variable every
    # AWS SDK reads too.
    aws_region: str | None = None

    # --- events
    events_backend: EventsBackend = EventsBackend.POSTGRES
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_connect_url: str = "http://localhost:8083"  # 5.2: Kafka Connect REST (events profile)
    # 5.3: topics the consumers create when missing (as Debezium's topic.creation.default.*);
    # the cloud sets 6 and 3 (BLUEPRINT 10.2). DLQ topics always get 1 partition.
    kafka_topic_partitions: int = 3
    kafka_replication_factor: int = 1
    # How long a silent (crashed) consumer keeps its partitions: librdkafka's default 45 s;
    # the 5.3 proof sets 10 s so a restart after a kill doesn't wait (broker minimum 6 s).
    kafka_session_timeout_ms: int = 45_000
    # 6.2b (ADR-038): how every Kafka client of ours authenticates. The laptop's Compose
    # broker is PLAINTEXT on loopback (the default, unchanged); the Strimzi cluster has one
    # listener, TLS + SCRAM-SHA-512, so the chart sets SASL_SSL, the user (one KafkaUser per
    # process, least-privilege ACLs), its password (a Secret) and the cluster CA's file.
    kafka_security_protocol: KafkaSecurityProtocol = KafkaSecurityProtocol.PLAINTEXT
    kafka_sasl_mechanism: KafkaSaslMechanism = KafkaSaslMechanism.SCRAM_SHA_512
    kafka_sasl_username: str | None = None
    kafka_sasl_password: SecretStr | None = None
    kafka_ssl_ca_location: Path | None = None  # PEM bundle; None = the system's CAs
    # 5.3 consumers create missing topics at start (the laptop). With topics as code
    # (KafkaTopic resources, 6.2b) the chart sets false: a missing topic is then an error that
    # names it, and the consumer's user needs no CREATE right.
    kafka_create_topics: bool = True

    # --- auth (the key files themselves are created in phase 1.4)
    jwt_private_key_path: Path = Path("var/keys/jwt.pem")
    jwt_public_key_path: Path = Path("var/keys/jwt.pub")
    jwt_issuer: str = "https://app.cashflow.local"
    local_master_key: SecretStr | None = None  # LocalKms, dev/test only
    kms_key_id: str | None = None  # cloud only
    oidc_entra_client_id: str | None = None
    oidc_entra_client_secret: SecretStr | None = None
    oidc_google_client_id: str | None = None
    oidc_google_client_secret: SecretStr | None = None
    # Seals the SSO login's 10-minute cookie (AES-256-GCM, 32 bytes base64; `make env`).
    sso_flow_key: SecretStr | None = None
    # The origin the browser uses: SSO's callback and the redirect after login (2.7). On the
    # laptop the Vite app proxies /api, so the cookie lands where the web app runs.
    public_web_url: str = "http://localhost:5173"
    # The api's database pool (6.6 amendment): per api process. The EKS demo shares one
    # db.t4g.micro (max_connections 100) with Temporal and Odoo, so it sets 2 + 2.
    api_db_pool_size: int = Field(default=5, ge=1, le=50)
    api_db_max_overflow: int = Field(default=5, ge=0, le=50)
    # Gmail push (3.1a): Pub/Sub signs each push with a Google OIDC token for this audience
    # and this service account. Either unset → `POST /webhooks/gmail` answers 404.
    gmail_push_audience: str | None = None
    gmail_push_service_account: str | None = None
    # Our OAuth client at Google (3.1b): `make gmail-connect` asks the mailbox owner for
    # gmail.readonly (+ gmail.send since 6.6) with it, and the worker refreshes access tokens
    # with it. A "Desktop app" client serves the laptop's loopback flow; the cloud's web flow
    # (Settings -> Mailbox, `/api/v1/connections/gmail/*`) needs a "Web application" client
    # whose redirect URI is <public_web_url>/api/v1/connections/gmail/callback.
    gmail_oauth_client_id: str | None = None
    gmail_oauth_client_secret: SecretStr | None = None
    # The Pub/Sub topic Gmail publishes to, `projects/<id>/topics/<name>` (6.6): the default of
    # the app's Connect form (Settings -> Mailbox). Empty = the form asks for it.
    gmail_pubsub_topic: str | None = None
    # Salesforce (4.0; docs/runbooks/salesforce.md). The sync's External Client App (client
    # credentials flow, run as a read-only integration user): `make crm-connect` reads them
    # here once and stores the secret sealed in the connection. Empty = no CRM.
    sf_client_id: str | None = None
    sf_client_secret: SecretStr | None = None
    # The seeding app (`make sf-seed`, laptop only): web-server flow with PKCE as the org's
    # admin; the token is used once and never stored. The secret is optional (an External
    # Client App can be set to not require it for the web-server flow).
    sf_seed_client_id: str | None = None
    sf_seed_client_secret: SecretStr | None = None
    # Demo 3 (3.10): the presenter's own sending address, registered as a customer contact
    # by `make demo-contact` (read from here, never from the command line, so it never
    # enters the repo, a shell history or a log line). Empty outside the live demo.
    demo_sender_email: SecretStr | None = None

    # --- MCP server (4.4, ADR-030; docs/runbooks/mcp.md). Our API is the OAuth authorization
    # server, the `mcp` process (`make mcp`) the protected resource. `mcp_resource_url` is
    # the MCP server's canonical URI (RFC 8707): the `aud` of every MCP access token and the
    # `resource` a client must ask for. `mcp_auth_issuer` is the API's own origin, where
    # `/.well-known/oauth-authorization-server` is served (RFC 8414). Both https in prod;
    # http only on localhost (the MCP spec's loopback exception for development).
    mcp_resource_url: str = "http://localhost:8001/mcp"
    mcp_auth_issuer: str = "http://localhost:8000"
    mcp_host: str = "127.0.0.1"  # the spec: a local server binds to localhost only
    mcp_port: int = Field(default=8001, gt=0, lt=65536)
    # Browser origins allowed to call the MCP endpoint (an `Origin` header not listed: 403;
    # no `Origin`, as from Claude Code: allowed). Comma-separated; empty = none.
    mcp_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Pre-registered public OAuth clients (MCP spec: pre-registration first). Comma-separated
    # `client_id=redirect_uri` pairs; the redirect URI is matched exactly. The default is
    # Claude Code with a fixed callback port (`claude mcp add ... --callback-port 8721`).
    # 6.6c: one entry may list several exact URIs separated by "|". The defaults add the two
    # AI apps' documented callbacks: Claude (claude.com/docs/connectors/building/
    # authentication: "register exactly this redirect URI: https://claude.ai/api/mcp/
    # auth_callback") and ChatGPT's stable one (developers.openai.com/apps-sdk/build/auth:
    # https://chatgpt.com/connector_platform_oauth_redirect, used when the authorization server
    # returns RFC 9207 `iss`, which ours does). Claude's "Your own OAuth client" field takes the
    # client id `claude-ai`; ChatGPT's predefined client `chatgpt`.
    mcp_oauth_clients: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "cashflow-claude-code=http://localhost:8721/callback",
            "claude-ai=https://claude.ai/api/mcp/auth_callback",
            "chatgpt=https://chatgpt.com/connector_platform_oauth_redirect",
        ]
    )
    # 6.6c: pre-registered clients made CONFIDENTIAL: `client_id=<sha256 hex of its secret>`,
    # comma-separated. Only the hash is configured (the secret is 32+ random bytes, generated
    # by the operator and typed once into the AI app's "client secret" field), so a leaked
    # ConfigMap gives nothing to replay. Such a client must authenticate at the token endpoint
    # (client_secret_post or client_secret_basic). Empty = every pre-registered client public.
    mcp_client_secret_hashes: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # 6.6c: Dynamic Client Registration (RFC 7591) is open only for redirect URIs on these
    # hosts (exact host names, https only). Defaults: Claude's and ChatGPT's callback hosts
    # (sources above). Empty = no registration endpoint (not advertised, 404).
    mcp_dcr_allowed_redirect_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["claude.ai", "chatgpt.com"]
    )

    # --- onboarding (6.6c, ADR-043): platform console, invites, self-service connections
    # The one-time setup token that creates the FIRST platform admin (POST
    # /api/v1/platform/setup); refused once any platform user exists. 32+ characters. Unset =
    # no setup possible (create staff another way). On EKS: Secrets Manager `app-env`.
    platform_bootstrap_token: SecretStr | None = None
    # How platform e-mails (invitations, password resets) leave: none (the admin copies the
    # invitation link the UI shows), log (one line naming the recipient's domain, never the
    # link), file (dev: var/sent_mail/platform/, refused in prod), ses (AWS SES v2 from
    # SES_SENDER_EMAIL, credentials from Pod Identity; needs a domain: ADR-043 amendment),
    # gmail (6.6d: the platform mailbox a platform admin connects in /platform, gmail.send).
    platform_mailer: PlatformMailerKind = PlatformMailerKind.NONE
    ses_sender_email: str | None = None
    ses_region: str | None = None  # default: AWS_REGION, else S3_REGION
    # 6.6d: what the platform mailbox may send in one UTC day. Google: a personal Gmail
    # account is limited at "more than 500 emails sent in a day"
    # (support.google.com/mail/answer/22839, read 18 Dec 2026); 400 leaves headroom.
    platform_mail_daily_cap: int = Field(default=400, ge=1, le=500)
    # An invitation link works once, for this many hours (ADR-043: 72 h).
    invite_ttl_hours: int = Field(default=72, ge=1, le=168)
    # 6.6d: a password-reset link works once, for this many minutes (product owner: 30).
    password_reset_ttl_minutes: int = Field(default=30, ge=5, le=60)
    # Hosts a connector may reach although they resolve to a private address (an ERP inside
    # the cluster, e.g. odoo.odoo.svc.cluster.local; plain http is accepted for these only).
    # Every other connector URL must be https and resolve to public addresses only (SSRF).
    connector_private_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- LLM gateway
    llm_mode: LlmMode = LlmMode.REPLAY
    # 3.10: the worker-agents process loads the local embedding model (bge-m3, ~2.7 GB of
    # RAM) on the first email it embeds in live/record mode. False = no local model in this
    # process: `embed_email` / `embed_dispute` fail fast and the workflows carry on without
    # the vector (best effort; `make embed-backfill` indexes later). For the 8 GB laptop.
    local_embeddings: bool = True
    llm_fixtures_dir: Path = REPO_ROOT / "backend" / "tests" / "fixtures" / "llm"
    # The laptop's stand-in for bank SFTP (BLUEPRINT 2.3): one folder per tenant slug.
    bank_drop_dir: Path = REPO_ROOT / "var" / "bank_drop"
    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    # ADR-031: OpenRouter, pinned to Anthropic as the only upstream, `global` tier only.
    openrouter_api_key: SecretStr | None = None
    # Which provider the `global` tier tries first. Default: Anthropic directly. A
    # `uae_*` tenant is never affected: OpenRouter isn't in those tiers (catalog check).
    llm_global_primary: GlobalPrimary = GlobalPrimary.ANTHROPIC
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: SecretStr | None = None
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str | None = None

    # --- rate limits (section 17). Defaults for every tenant; per-tenant plans come later.
    rate_limit_user_per_minute: int = Field(default=300, gt=0)  # A1
    rate_limit_tenant_per_minute: int = Field(default=3000, gt=0)  # A2
    rate_limit_upload_per_hour: int = Field(default=30, gt=0)  # A3, bank-file uploads
    rate_limit_export_per_minute: int = Field(default=10, gt=0)  # A4, report exports
    rate_limit_anonymous_per_minute: int = Field(default=60, gt=0)  # A5, per IP
    rate_limit_refresh_per_minute: int = Field(default=10, gt=0)  # L4, per user
    # 6.2a (live run, 6 Dec 2026): a rotated refresh token is still accepted once for this
    # long, because a reload or a second tab can lose the response that carried its successor.
    # Okta's "grace period for token rotation" defaults to 30 s (range 0-60). 0 = strict.
    refresh_reuse_grace_seconds: int = Field(default=30, ge=0, le=60)
    rate_limit_mcp_per_minute: int = Field(default=60, gt=0)  # A6, per user + MCP client
    rate_limit_invite_per_hour: int = Field(default=20, gt=0)  # A7, invitations per tenant
    rate_limit_tenant_create_per_hour: int = Field(default=10, gt=0)  # A8, per platform user
    rate_limit_dcr_per_hour: int = Field(default=10, gt=0)  # A9, client registrations per IP
    # 6.6d: password-reset requests (OWASP Forgot Password Cheat Sheet: rate-limit the form).
    rate_limit_reset_per_ip_per_hour: int = Field(default=20, gt=0)  # A10, per client IP
    rate_limit_reset_per_account_per_hour: int = Field(default=3, gt=0)  # A11, per account

    # --- observability and web
    otel_exporter_otlp_endpoint: str | None = None
    # 6.2: the /livez + /readyz port of the processes without an HTTP server of their own
    # (worker-workflows, worker-agents, the event processes); the probes of Kubernetes call
    # it. 0 = off (the laptop default); the Helm chart sets 8090.
    health_port: int = Field(default=0, ge=0, lt=65536)
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator(
        "cors_origins",
        "mcp_allowed_origins",
        "mcp_oauth_clients",
        "mcp_client_secret_hashes",
        "mcp_dcr_allowed_redirect_hosts",
        "connector_private_hosts",
        mode="before",
    )
    @classmethod
    def _split_cors(cls, value: object) -> object:
        """CORS_ORIGINS (and the two MCP lists) are comma-separated in the environment."""
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value

    @field_validator("s3_secret_key")
    @classmethod
    def _s3_key_pair(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        """Static S3 keys come as a pair (RustFS) or not at all (AWS: Pod Identity, 6.6)."""
        if (info.data.get("s3_access_key") is None) != (value is None):
            raise ValueError("S3_ACCESS_KEY and S3_SECRET_KEY: set both (RustFS) or neither (AWS)")
        return value

    @model_validator(mode="after")
    def _check_rules(self) -> Self:
        problems: list[str] = []
        url = make_url(self.database_url.get_secret_value())
        if url.username in FORBIDDEN_APP_DB_USERS:
            problems.append(
                f"DATABASE_URL uses the role '{url.username}'. The app must use cashflow_app "
                "(no BYPASSRLS), or row-level security would not protect tenants"
            )
        if not url.password:
            problems.append("DATABASE_URL has no password")
        problems += kafka_auth_problems(self)
        problems += s3_credential_problems(self)
        problems += onboarding_problems(self)
        if self.app_env is AppEnv.PROD:
            if self.local_master_key is not None:
                problems.append("LOCAL_MASTER_KEY must not be set in prod (use KMS_KEY_ID)")
            if self.kms_key_id is None:
                problems.append("KMS_KEY_ID is required in prod")
            if self.llm_mode is not LlmMode.LIVE:
                problems.append("LLM_MODE must be 'live' in prod")
        elif self.local_master_key is None and self.kms_key_id is None:
            # A test-mode process may use the real KMS (6.6: the demo seed Job runs
            # APP_ENV=test + LLM_MODE=replay against the cloud's KMS key, so what it seals the
            # prod pods can open). Otherwise the laptop's LocalKms key.
            problems.append(
                "LOCAL_MASTER_KEY is required outside prod (run `make env`), or KMS_KEY_ID"
            )
        if problems:
            raise ValueError("; ".join(problems))
        return self


class MigratorSettings(BaseSettings):
    """The only setting Alembic needs. Kept apart so CI can migrate without app secrets."""

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    database_migrator_url: SecretStr


def kafka_auth_problems(settings: Settings) -> list[str]:
    """6.2b (ADR-038): Kafka settings that can't work, or aren't safe, named before start.

    - SASL needs a user and a password (never one without the other).
    - A CA file must exist (a missing mount fails here, not as a TLS error per connection).
    - In prod, Kafka mode must encrypt and authenticate: SASL_SSL only (no plaintext listener
      exists on the Strimzi cluster; this stops a wrong value from even trying)."""
    problems: list[str] = []
    protocol = settings.kafka_security_protocol
    sasl = protocol in (KafkaSecurityProtocol.SASL_SSL, KafkaSecurityProtocol.SASL_PLAINTEXT)
    if sasl and not (settings.kafka_sasl_username and settings.kafka_sasl_password):
        problems.append(
            f"KAFKA_SECURITY_PROTOCOL={protocol.value} needs KAFKA_SASL_USERNAME and "
            "KAFKA_SASL_PASSWORD"
        )
    if not sasl and (settings.kafka_sasl_username or settings.kafka_sasl_password):
        problems.append(
            f"KAFKA_SASL_USERNAME / KAFKA_SASL_PASSWORD are set but KAFKA_SECURITY_PROTOCOL="
            f"{protocol.value} would not send them (use SASL_SSL)"
        )
    ca = settings.kafka_ssl_ca_location
    if ca is not None and not ca.is_file():
        problems.append("KAFKA_SSL_CA_LOCATION does not name a readable file")
    if (
        settings.app_env is AppEnv.PROD
        and settings.events_backend is EventsBackend.KAFKA
        and protocol is not KafkaSecurityProtocol.SASL_SSL
    ):
        problems.append("Kafka mode in prod needs KAFKA_SECURITY_PROTOCOL=SASL_SSL (TLS + SCRAM)")
    return problems


def s3_credential_problems(settings: Settings) -> list[str]:
    """6.6 (ADR-042): S3 credentials that can't work, or aren't safe, named before start.

    - (The pair rule, one key without the other, is the field validator `_s3_key_pair`.)
    - RustFS (S3_ENDPOINT_URL set) has no IAM: it needs the pair.
    - In prod no static key is allowed: the pods get short-lived credentials from their
      platform (EKS Pod Identity; Azure workload identity), which leave nothing to leak or
      rotate. A key left in a Secret would silently win over Pod Identity in boto3's chain."""
    problems: list[str] = []
    has_access = settings.s3_access_key is not None
    has_secret = settings.s3_secret_key is not None
    if settings.s3_endpoint_url and not (has_access and has_secret):
        problems.append("S3_ENDPOINT_URL is set (RustFS) but S3_ACCESS_KEY / S3_SECRET_KEY are not")
    if settings.app_env is AppEnv.PROD and (has_access or has_secret):
        problems.append(
            "S3_ACCESS_KEY / S3_SECRET_KEY must not be set in prod (the pods use EKS Pod "
            "Identity: no static AWS keys)"
        )
    return problems


def onboarding_problems(settings: Settings) -> list[str]:
    """6.6c: onboarding settings that can't work, or aren't safe, named before start."""
    problems: list[str] = []
    token = settings.platform_bootstrap_token
    if token is not None and len(token.get_secret_value()) < 32:
        problems.append("PLATFORM_BOOTSTRAP_TOKEN needs at least 32 characters")
    if settings.platform_mailer is PlatformMailerKind.SES and not settings.ses_sender_email:
        problems.append("PLATFORM_MAILER=ses needs SES_SENDER_EMAIL (a verified SES identity)")
    if settings.platform_mailer is PlatformMailerKind.FILE and settings.app_env is AppEnv.PROD:
        problems.append("PLATFORM_MAILER=file writes invitation links to disk: dev/test only")
    for entry in settings.mcp_client_secret_hashes:
        client_id, sep, digest = entry.partition("=")
        if not sep or not client_id.strip() or len(digest.strip()) != 64:
            problems.append(
                f"MCP_CLIENT_SECRET_HASHES entry {client_id.strip() or entry!r}: use "
                "client_id=<sha256 hex of the secret>"
            )
    return problems


def mcp_https_problem(settings: Settings) -> str | None:
    """4.4: in prod the MCP authorization server and resource must be https (the MCP spec:
    http only on localhost). Not a start-up error for every process: the API then simply
    doesn't offer MCP authorization, and the `mcp` process refuses to start."""
    if settings.app_env is not AppEnv.PROD:
        return None
    wrong = [
        name.upper()
        for name in ("mcp_resource_url", "mcp_auth_issuer")
        if not str(getattr(settings, name)).startswith("https://")
    ]
    return f"{', '.join(wrong)} must be https:// in prod" if wrong else None


def load_settings() -> Settings:
    """Read the settings, or stop the process with a readable list of what's wrong.

    Only names and reasons are printed, never values, so a secret can't leak into a log.
    """
    try:
        return Settings()  # type: ignore[call-arg]  # required fields come from the environment
    except ValidationError as exc:
        lines = []
        for err in exc.errors(include_input=False, include_url=False):
            name = ".".join(str(p) for p in err["loc"]).upper() or "SETTINGS"
            lines.append(f"  - {name}: {err['msg']}")
        sys.exit("cashflow: invalid configuration, refusing to start:\n" + "\n".join(lines))
